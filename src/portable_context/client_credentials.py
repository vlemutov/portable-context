"""Owner-local OAuth cache. On Windows the envelope is bound to this OS user by DPAPI."""
import base64
import ctypes
import json
import os
from pathlib import Path

from .core import atomic_write, canonical, digest


def cache_path(resource, profile):
    name = digest(canonical([resource, str(Path(profile).resolve()), 'portable-context-desktop']))
    return Path.home() / '.portable-context' / 'oauth' / (name + '.json')


def _dpapi(data, encrypt):
    class Blob(ctypes.Structure):
        _fields_ = [('size', ctypes.c_uint32), ('data', ctypes.c_void_p)]

    buffer = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buffer, ctypes.c_void_p))
    output = Blob()
    crypt = ctypes.windll.crypt32
    function = crypt.CryptProtectData if encrypt else crypt.CryptUnprotectData
    if not function(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(output)):
        raise ValueError('Cannot access OAuth credentials for this OS user; run connect again')
    try:
        return ctypes.string_at(output.data, output.size)
    finally:
        ctypes.windll.kernel32.LocalFree(ctypes.c_void_p(output.data))


def save(path, tokens):
    data = canonical(tokens)
    if os.name == 'nt':
        data = base64.b64encode(_dpapi(data.encode(), True)).decode()
    atomic_write(path, data)


def read(path):
    if not path.exists():
        return {}
    if os.name != 'nt' and (path.stat().st_mode & 0o077 or path.stat().st_uid != os.getuid()):
        raise ValueError('OAuth credential file must be accessible only to its owner')
    data = path.read_bytes()
    if os.name == 'nt':
        data = _dpapi(base64.b64decode(data, validate=True), False)
    return json.loads(data)
