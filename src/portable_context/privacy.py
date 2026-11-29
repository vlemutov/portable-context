"""Local, deterministic best-effort secret screening. Never return matched values."""
import io
import base64
import json
import re
import zipfile

CREDENTIAL_NAMES = r'(?:password|passwd|secret_key|access_token|api_key|auth_secret)'
CREDENTIAL_FIELD = re.compile(CREDENTIAL_NAMES, re.I)
PLACEHOLDER = re.compile(r'(?:<(?:hidden|redacted|masked)>|\*{3,}|\.{3}|…|\[REDACTED:(?:credential|provider_key|bearer|private_key)\])', re.I)
# Only a complete Markdown code span naming a credential file is a reference.
# Slashes in an ordinary password or a URL do not make the assignment safe.
FILE_REFERENCE = re.compile(
    r'`(?:[A-Za-z]:)?[\\/]?(?:[\w.~-]+[\\/])+'
    r'(?:[\w.-]*[-_.])?(?:password|passwd|secret[-_]key|api[-_]key|access[-_]token|id_rsa|id_ed25519)'
    r'(?:\.(?:txt|key|pem))?`', re.I)


def reference_or_mask(value):
    return PLACEHOLDER.fullmatch(value) or FILE_REFERENCE.fullmatch(value)


PATTERNS = [
    ('private_key', re.compile(r'-----BEGIN (?:[A-Z0-9 ]+ )?PRIVATE KEY-----[\s\S]*?(?:-----END (?:[A-Z0-9 ]+ )?PRIVATE KEY-----|$)')),
    ('provider_key', re.compile(r'\b(?:sk-(?:ant-)?[A-Za-z0-9_-]{20,}|gh[pousr]_[A-Za-z0-9]{30,}|github_pat_[A-Za-z0-9_]{30,}|AKIA[A-Z0-9]{16})\b')),
    ('bearer', re.compile(r'(?i)\bBearer\s+[A-Za-z0-9._~+/=-]{24,}')),
    ('credential', re.compile(
        r'''["']?\b''' + CREDENTIAL_NAMES + r'''["']?\s*[:=]\s*'''
        r'''(?:"((?:\\.|[^"\\\r\n])*)"|'((?:\\.|[^'\\\r\n])*)'|["']?([^\s"',;}]{8,}))''', re.I)),
]


def screen_text(text, redact=False, *, lengths=None):
    counts = {}
    for kind, pattern in PATTERNS:
        def replace(match):
            value = match.group()
            if kind == 'credential':
                value = next(group for group in match.groups() if group is not None)
                if len(value) < 8 or reference_or_mask(value):
                    return match.group()
            counts[kind] = counts.get(kind, 0) + 1
            if lengths is not None:
                lengths.setdefault(kind, len(value))
            return '[REDACTED:' + kind + ']' if redact else match.group()
        if redact:
            text = pattern.sub(replace, text)
        else:
            for match in pattern.finditer(text):
                replace(match)
    return text, counts


def screen_value(value, redact=False, *, lengths=None):
    # Walk keys too: a credential in a metadata key must not survive a redaction.
    counts = {}
    def walk(v):
        if isinstance(v, str):
            result, found = screen_text(v, redact, lengths=lengths)
            for k, n in found.items():
                counts[k] = counts.get(k, 0) + n
            return result
        if isinstance(v, list):
            return [walk(x) for x in v]
        if isinstance(v, dict):
            if v.get('type')=='base64' and isinstance(v.get('data'),str):
                try:
                    decoded=base64.b64decode(v['data'],validate=True)
                except ValueError:
                    counts['invalid_embedded_data']=counts.get('invalid_embedded_data',0)+1
                    return {'type':'omitted','reason':'invalid_embedded_data'} if redact else v
                found,_=screen_bytes(decoded, lengths=lengths)
                for k,n in found.items():
                    counts[k]=counts.get(k,0)+n
                if found and redact:
                    return {'type':'omitted','reason':'secret_detected'}
            out = {}
            for k, val in v.items():
                # Structured credentials may not be adjacent after recursion.
                if (CREDENTIAL_FIELD.fullmatch(k) and isinstance(val, str) and len(val) >= 8
                        and not reference_or_mask(val)):
                    if lengths is not None:
                        lengths.setdefault('credential', len(val))
                    counts['credential'] = counts.get('credential', 0) + 1
                    out[walk(k)] = '[REDACTED:credential]' if redact else val
                else:
                    out[walk(k)] = walk(val)
            return out
        return v
    result = walk(value)
    return result, counts


def screen_bytes(data, *, lengths=None):
    """Inspect text and bounded ZIP members (including Office XML). Opaque data is explicit."""
    findings = {}
    inspected = 0
    def scan(raw):
        nonlocal inspected
        try:
            text = raw.decode('utf-8-sig')
        except UnicodeDecodeError:
            return False
        inspected += 1
        _, counts = screen_text(text, lengths=lengths)
        try:
            _, structured = screen_value(json.loads(text), lengths=lengths)
            for k,n in structured.items():
                counts[k] = max(n, counts.get(k,0))
        except (ValueError, TypeError):
            pass
        for k,n in counts.items():
            findings[k] = findings.get(k,0) + n
        return True
    opaque = not scan(data)
    if zipfile.is_zipfile(io.BytesIO(data)):
        with zipfile.ZipFile(io.BytesIO(data)) as archive:
            members = archive.infolist()
            if len(members)>10000 or sum(m.file_size for m in members)>128*1024*1024:
                return {'scan_limit':1}, 'partial'
            opaque = False
            for member in members:
                if not member.is_dir():
                    try:
                        opaque |= not scan(archive.read(member))
                    except (RuntimeError, zipfile.BadZipFile):
                        return {'unreadable_archive':1}, 'partial'
    return findings, 'partial' if opaque and inspected else ('opaque' if opaque else 'text_scanned')
