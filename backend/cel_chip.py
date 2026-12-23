"""Read the array type from an Affymetrix CEL header (standard library only)."""
import gzip
import io
import re
from typing import Optional

_HEADER_BYTES = 512 * 1024
# Text (v3) and binary (v4) CEL files: "... HG-U133A.1sq ..." in the DatHeader line.
_DAT_HEADER_CHIP = re.compile(rb"([A-Za-z0-9][A-Za-z0-9_\-]*)\.1sq")
# Command Console CEL files: UTF-16BE parameter name, int32 byte length, UTF-16BE value.
_CONSOLE_KEY = "affymetrix-array-type".encode("utf-16-be")


def cel_array_type(contents: bytes, compressed: bool = False) -> Optional[str]:
    """Return the array type (CDF name, e.g. ``HG-U133A``), or None if it cannot be read."""
    if compressed:
        with gzip.GzipFile(fileobj=io.BytesIO(contents), mode="rb") as stream:
            header = stream.read(_HEADER_BYTES)
    else:
        header = contents[:_HEADER_BYTES]

    position = header.find(_CONSOLE_KEY)
    if position >= 0:
        start = position + len(_CONSOLE_KEY)
        length = int.from_bytes(header[start:start + 4], "big")
        value = header[start + 4:start + 4 + length]
        if 0 < length <= 256 and len(value) == length:
            try:
                name = value.decode("utf-16-be").strip("\x00 ")
            except UnicodeDecodeError:
                name = ""
            if name:
                return name
    match = _DAT_HEADER_CHIP.search(header)
    return match.group(1).decode("ascii") if match else None
