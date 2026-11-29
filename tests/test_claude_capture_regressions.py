import io
import json
from pathlib import Path
import tempfile
import unittest
import zipfile

from portable_context.attribution import view
from portable_context.capture import capture
from portable_context.claude_code import convert
from portable_context.privacy import screen_bytes, screen_text, screen_value


MESSAGE_ID = '12345678-abcd-4000-8000-123456789abc'
STAMP = '2026-01-02T12:34:56Z'


def message(text, **fields):
    return dict(source='claude-code', instance='fixture', conversation_id='session',
                message_id=MESSAGE_ID, timestamp=STAMP, role='user', text=text, **fields)


class SecretScreening(unittest.TestCase):
    def test_literal_masks_and_documented_path_survive_both_policies(self):
        reference = '`STATE/restic-password`'
        for value in ('<hidden>', '<REDACTED>', '***', '…', '[REDACTED:credential]', reference):
            record = message(f'Example: password: {value} in the guide',
                             raw={'secret_key': value},
                             payloads=[{'kind': 'tool_result', 'value': {'text': f"{{'secret_key': '{value}'}}"}}])
            with self.subTest(value=value), tempfile.TemporaryDirectory() as tmp:
                for policy in ('block', 'redact'):
                    report = capture([record], Path(tmp) / policy, secret_policy=policy)
                    self.assertEqual(report['redacted_records'], 0)
                    self.assertEqual(report['stored_occurrences'], 1)
                    self.assertEqual(report['quarantined_files'], 0)
                self.assertEqual(screen_value(record, redact=True), (record, {}))

    def test_exemptions_apply_only_to_complete_values(self):
        for value in ('<hidden>suffix', '[REDACTED:credential]suffix',
                      'actual/secret', '`actual-secret`', '`STATE/restic-password`suffix',
                      'prefix [REDACTED:credential] suffix'):
            with self.subTest(value=value):
                for item in ({'password': value}, f'password="{value}"'):
                    filtered, counts = screen_value(item, redact=True)
                    self.assertIn('credential', counts)
                    self.assertNotIn(value, str(filtered))

    def test_genuine_secrets_next_to_placeholders(self):
        examples = {'provider_key': 'sk-' + 'A' * 30, 'bearer': 'Bearer ' + 'Z' * 28,
                    'private_key': '-----BEGIN PRIVATE KEY-----\n[REDACTED:credential]\n-----END PRIVATE KEY-----',
                    'credential': 'password="a synthetic password"'}
        for category, literal in examples.items():
            with self.subTest(category=category):
                text = f'secret_key="<hidden>"\n{literal}'
                self.assertIn(category, screen_text(text)[1])
                filtered, counts = screen_text(text, redact=True)
                self.assertIn(category, counts)
                self.assertNotIn(literal, filtered)
                self.assertIn('<hidden>', filtered)
        embedded = '`' + examples['provider_key'] + '/restic-password`'
        self.assertIn('provider_key', screen_value({'password': embedded})[1])

    def test_block_reports_only_safe_locators_category_and_length(self):
        literal = 'synthetic-password'
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            file = root / 'input.txt'
            file.write_text('password=' + literal, encoding='utf-8')
            for part, record in [('record', message('password=' + literal)),
                                 ('file', message('example', attachments=[{'path': str(file)}]))]:
                with self.subTest(part=part), self.assertRaises(ValueError) as err:
                    capture([record], root / 'blocked', [root])
                detail = str(err.exception)
                for expected in (part, MESSAGE_ID, STAMP, 'credential', f'{len(literal)} chars'):
                    self.assertIn(expected, detail)
                self.assertNotIn(literal, detail)
                self.assertNotIn(str(file), detail)
                self.assertFalse((root / 'blocked').exists())
            hostile = dict(message('password=' + literal), message_id=literal, timestamp=literal)
            with self.assertRaisesRegex(ValueError, 'message_id=sha256:') as err:
                capture([hostile], root / 'blocked')
            self.assertNotIn(literal, str(err.exception))
            self.assertIn('time=unknown', str(err.exception))

    def test_archive_members_still_screened(self):
        data = io.BytesIO()
        with zipfile.ZipFile(data, 'w', zipfile.ZIP_DEFLATED) as archive:
            archive.writestr('safe.json', json.dumps({'password': '<hidden>'}))
            archive.writestr('secret.json', json.dumps({'password': 'test-only-value'}))
        lengths = {}
        counts, _ = screen_bytes(data.getvalue(), lengths=lengths)
        self.assertEqual(counts, {'credential': 1})
        self.assertEqual(lengths, {'credential': len('test-only-value')})


class ClaudeCodeEvents(unittest.TestCase):
    def test_command_permissions_keeps_tool_names_as_application_context(self):
        for allowed_tools in ([], ['Read', 'Write']):
            with self.subTest(allowed_tools=allowed_tools), tempfile.TemporaryDirectory() as tmp:
                attachment = {'type': 'command_permissions', 'allowedTools': allowed_tools}
                native = {'type': 'attachment', 'sessionId': 'session', 'uuid': MESSAGE_ID,
                          'renderedRole': 'user', 'attachment': attachment}
                log = Path(tmp) / 'session.jsonl'
                log.write_text(json.dumps(native), encoding='utf-8')
                (row,), report = convert([log], 'fixture')
                self.assertEqual(report['warnings'], [])
                self.assertEqual(report['classifications'], {'attachment_context': 1})
                self.assertEqual(row['message_id'], MESSAGE_ID)
                self.assertEqual(row['raw']['attachment'], attachment)
                self.assertEqual((row['role'], view(row)['content_kind']), ('system', 'attachment_context'))
                self.assertFalse(row.get('payloads'))
                self.assertFalse(row.get('attachments'))

    def test_service_taxonomy_preserves_source_and_identity(self):
        flows = [{'event_id': 'sample', 'tool_name': 'Read', 'touched': ['a.txt']}]
        parents = [{'id': 'previous', 'type': 'session', 'via': 'example'}]
        hook = {'type': 'hook_additional_context', 'content': ['sample context'],
                'hookEvent': 'SessionStart', 'hookName': 'fixture', 'toolUseID': 'tool-id'}
        items = [
            {'type': 'data-flow-records', 'records': flows},
            {'type': 'data-flow-incomplete', 'reason': 'interrupted'},
            {'type': 'derived-from', 'sessions': parents},
            {'type': 'attachment', 'uuid': MESSAGE_ID, 'attachment': hook,
             'renderedRole': 'user', 'rendered': 'duplicate rendering'},
            {'type': 'future-event', 'opaque': 'preserve'},
            {'type': 'attachment', 'attachment': {'type': 'future-context', 'opaque': 'preserve'}},
        ]
        with tempfile.TemporaryDirectory() as tmp:
            log = Path(tmp) / 'session.jsonl'
            log.write_text('\n'.join(json.dumps(dict(row, sessionId='session')) for row in items),
                           encoding='utf-8')
            records, report = convert([log], 'fixture')
            repeated, _ = convert([log, log], 'fixture')
        ids = [row['message_id'] for row in records]
        self.assertEqual(ids, [row['message_id'] for row in repeated])
        self.assertEqual(len(set(ids)), len(items))
        self.assertEqual(ids[3], MESSAGE_ID)
        self.assertEqual(report['classifications'],
                         {'session_metadata': 2, 'structural_event': 1, 'attachment_context': 1})
        warnings = [w for w in report['warnings'] if w['type'] == 'unknown_record_type']
        self.assertEqual({w['message_id'] for w in warnings}, set(ids[4:]))
        for row, native, kind in zip(records, items, ('session_metadata', 'session_metadata',
                                                      'structural_event', 'attachment_context')):
            self.assertEqual(row['role'], 'system')
            self.assertEqual(view(row)['content_kind'], kind)
            legacy = dict(row, raw=native, role='user')
            self.assertEqual((view(legacy)['role'], view(legacy)['content_kind']), ('system', kind))
            self.assertFalse(row.get('attachments'))
        self.assertEqual(records[0]['raw']['event']['records'], flows)
        self.assertEqual(records[1]['raw']['event']['reason'], 'interrupted')
        self.assertEqual(records[2]['raw']['event']['sessions'], parents)
        self.assertFalse(records[2].get('fork_of'))
        self.assertEqual(records[3]['raw']['attachment'], hook)
        self.assertNotIn('duplicate rendering', json.dumps(records[3]))
        for row, native in zip(records[4:], items[4:]):
            self.assertEqual(row['role'], 'system')
            payload, = row['payloads']
            self.assertEqual(payload['kind'], 'service_event')
            self.assertEqual(payload['value'], dict(native, sessionId='session'))
