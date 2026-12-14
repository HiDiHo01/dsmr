"""Read and display one real, plaintext P1 telegram from serial, TCP or a file.

Private output: never share unredacted meter identifiers or consumption data.
Requires dsmr-parser; USB serial additionally requires pyserial.
Exit codes: 0 = full OBIS coverage, 1 = fatal error, 2 = incomplete coverage.
"""

from __future__ import annotations

import argparse
import json
import re
import socket
import sys
import time
from collections.abc import Callable
from importlib.metadata import version
from pathlib import Path
from typing import Any

MAX_BYTES = 1_000_000
PROFILES = ('2.2', '4', '5', '5B', '5L', '5S', 'Q3D', '5EONHU')
_START = re.compile(rb'(?:\A|\n)(/)')
_END = re.compile(rb'(?m)^![0-9A-Fa-f]{0,4}\r?\n')
_OBIS_LINE = re.compile(r'(?m)^(?P<code>\d+-\d+:\d+\.\d+\.\d+(?:\*\d+)?)(?=\(|[ \t]|\r?$)')


def _extract_frame(data: bytes | bytearray) -> bytes | None:
    """Find a complete frame starting at a line boundary."""
    start = _START.search(data)
    while start is not None:
        following = _START.search(data, start.end())
        end = _END.search(data, start.end())
        if end is not None and (following is None or end.start() < following.start()):
            return bytes(data[start.start(1):end.end()])
        start = following
    return None


def _read_stream(read_chunk: Callable[[int], bytes], timeout: float, *, eof: bool) -> bytes:
    """Collect a complete bounded frame, tolerating partial initial telegrams."""
    deadline = time.monotonic() + timeout
    data = bytearray()
    while time.monotonic() < deadline and len(data) < MAX_BYTES:
        chunk = read_chunk(min(4096, MAX_BYTES - len(data)))
        if not chunk:
            if eof:
                raise ConnectionError('Stream closed before a complete P1 telegram arrived.')
            continue
        data.extend(chunk)
        frame = _extract_frame(data)
        if frame is not None:
            return frame
    raise TimeoutError('No complete P1 telegram within timeout or 1 MB capture limit.')


def _read_tcp(host: str, port: int, timeout: float) -> bytes:
    """Receive a telegram from a raw TCP P1 server."""
    with socket.create_connection((host, port), timeout=timeout) as connection:
        connection.settimeout(min(timeout, 1.0))

        deadline = time.monotonic() + timeout
        data = bytearray()
        while len(data) < MAX_BYTES and time.monotonic() < deadline:
            connection.settimeout(min(1.0, max(0.001, deadline - time.monotonic())))
            try:
                chunk = connection.recv(min(4096, MAX_BYTES - len(data)))
            except TimeoutError:
                continue
            if not chunk:
                raise ConnectionError('TCP connection closed before a complete telegram.')
            data.extend(chunk)
            frame = _extract_frame(data)
            if frame is not None:
                return frame
        raise TimeoutError('No complete P1 telegram within timeout or 1 MB capture limit.')


def _read_serial(port: str, settings: dict, timeout: float, request_line: bool) -> bytes:
    """Read a physical P1 USB cable using released parser profile settings."""
    import serial

    connection = serial.Serial(port=None, **{**settings, 'timeout': min(timeout, 0.25)})
    connection.port = port
    connection.dtr = request_line
    connection.rts = request_line
    with connection:
        return _read_stream(connection.read, timeout, eof=False)


def _read_file(path: Path) -> bytes:
    """Read one captured frame without altering original CRC bytes."""
    with path.open('rb') as stream:
        data = stream.read(MAX_BYTES + 1)
    if len(data) > MAX_BYTES:
        raise ValueError('Capture exceeds 1 MB.')
    frame = _extract_frame(data)
    if frame is None:
        raise ValueError('No complete plaintext P1 telegram found in file.')
    return frame



# NEW: capture the real parser's per-register outcomes without altering values.
class _TrackedParser:
    """Delegate to a profile value parser and record successful matches."""

    def __init__(self, value_parser: Any) -> None:
        """Keep the original parser and track its successful calls."""
        self._value_parser = value_parser
        self.successful: set[str] = set()

    def parse(self, line: str) -> Any:
        """Record success only after the underlying parser returns."""
        result = self._value_parser.parse(line)
        self.successful.add(line)
        return result


def _tracked_specification(specification: dict[str, Any]) -> tuple[dict[str, Any], list[tuple[str, re.Pattern[str], _TrackedParser]]]:
    """Copy the profile and wrap its value parsers without global mutation."""
    tracked_objects = []
    trackers = []
    for definition in specification['objects']:
        tracker = _TrackedParser(definition['value_parser'])
        pattern = re.compile(definition['obis_reference'], re.DOTALL | re.MULTILINE)
        trackers.append((definition['value_name'], pattern, tracker))
        tracked_objects.append({**definition, 'value_parser': tracker})
    return {**specification, 'objects': tracked_objects}, trackers


def _coverage(raw: str, trackers: list[tuple[str, re.Pattern[str], _TrackedParser]]) -> list[tuple[str, str, str]]:
    """Compare raw OBIS occurrences with successful real parser calls."""
    matches_by_offset: dict[int, list[tuple[str, bool]]] = {}
    for name, pattern, tracker in trackers:
        for match in pattern.finditer(raw):
            # Match the argument passed by re.findall in TelegramParser.
            argument = match.group(0) if not pattern.groups else (
                match.group(1) if pattern.groups == 1 else match.groups(default='')
            )
            matches_by_offset.setdefault(match.start(), []).append(
                (name, argument in tracker.successful)
            )
    rows = []
    for received in _OBIS_LINE.finditer(raw):
        candidates = matches_by_offset.get(received.start(), [])
        successful = [name for name, ok in candidates if ok]
        if successful:
            status, names = 'PARSED', ', '.join(successful)
        elif candidates:
            status, names = 'PARSE FAILED', ', '.join(name for name, _ in candidates)
        else:
            status, names = 'NO MATCH', '-'
        rows.append((received.group('code'), status, names))
    return rows


def _print_coverage(rows: list[tuple[str, str, str]], *, header_present: bool, crc_enabled: bool) -> None:
    """Print per-occurrence results and a separate framing summary."""
    parsed = sum(status == 'PARSED' for _, status, _ in rows)
    failed = sum(status == 'PARSE FAILED' for _, status, _ in rows)
    unmatched = len(rows) - parsed - failed
    print('\n=== OBIS PARSER COVERAGE ===')
    print(f'{"OBIS":<20} {"STATUS":<14} PARSER OBJECT')
    for code, status, names in rows:
        print(f'{code:<20} {status:<14} {names}')
    print(f'\nReceived: {len(rows)} | Parsed: {parsed} | Failed: {failed} | No match: {unmatched}')
    print(f'Coverage: {100 * parsed / len(rows):.2f}%' if rows else 'Coverage: N/A (no OBIS lines)')
    print(f'P1 identification: {"parsed" if header_present else "not available"}')
    print(f'CRC: {"validated" if crc_enabled else "not required by profile"}')
    print('Coverage counts received OBIS occurrences, not distinct JSON keys or HA entities.')
    print('NO MATCH means no profile pattern matched; it may be unsupported or malformed.')


def main() -> int:
    """Acquire real meter data and display raw, parsed and identification output."""
    cli = argparse.ArgumentParser(description=__doc__)
    source = cli.add_mutually_exclusive_group(required=True)
    source.add_argument('--serial', metavar='PORT', help='Physical USB P1 cable, e.g. COM5')
    source.add_argument('--tcp', nargs=2, metavar=('HOST', 'PORT'), help='Raw TCP P1 server')
    source.add_argument('--file', type=Path, help='Existing real P1 capture')
    cli.add_argument('--profile', choices=PROFILES, default='5')
    cli.add_argument('--timeout', type=float, default=30.0)
    cli.add_argument('--no-request-line', action='store_true', help='Leave DTR/RTS deasserted')
    args = cli.parse_args()
    try:
        if not 0 < args.timeout <= 300:
            raise ValueError('Timeout must be greater than zero and at most 300 seconds.')
        # Import clients first: avoids the parser 1.13.0 circular import.
        from dsmr_parser.clients.protocol import DSMR_VERSIONS
        from dsmr_parser.parsers import TelegramParser

        specification, serial_settings = DSMR_VERSIONS[args.profile]
        if specification.get('general_global_cipher'):
            raise ValueError('Encrypted profiles are not supported by this plaintext reader.')
        if args.serial:
            payload = _read_serial(args.serial, serial_settings, args.timeout, not args.no_request_line)
        elif args.tcp:
            host, port_text = args.tcp
            port = int(port_text)
            if not 1 <= port <= 65535:
                raise ValueError('TCP port must be between 1 and 65535.')
            payload = _read_tcp(host, port, args.timeout)
        else:
            payload = _read_file(args.file)
        raw = payload.decode('ascii')
        print(f'dsmr-parser: {version("dsmr-parser")} | Profile: {args.profile}')
        print('PRIVATE OUTPUT: redact meter identifiers and readings before sharing.')
        print('\n=== RAW TELEGRAM ===')
        print(raw, end='', flush=True)
        tracked_spec, trackers = _tracked_specification(specification)
        # Continue past ordinary ParseError so failed registers remain visible.
        # CRC validation and unexpected exceptions still abort the frame.
        telegram = TelegramParser(tracked_spec).parse(raw, throw_ex=False)
        print('\n=== PARSED OBIS REGISTERS ===')
        print(json.dumps(json.loads(telegram.to_json()), indent=2, ensure_ascii=False))
        identification = telegram.p1_identification
        print('\n=== P1 IDENTIFICATION ===')
        print(json.dumps(None if identification is None else {
            'manufacturer_code': identification.manufacturer_code,
            'baud_rate_code': identification.baud_rate_code,
            'identification': identification.identification,
            'raw_header': identification.raw_header,
        }, indent=2, ensure_ascii=False))
        rows = _coverage(raw, trackers)
        _print_coverage(
            rows, header_present=identification is not None,
            crc_enabled=bool(specification['checksum_support']),
        )
        return 0 if rows and all(status == 'PARSED' for _, status, _ in rows) else 2
    except Exception as exc:
        print(f'{type(exc).__name__}: {exc}', file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
