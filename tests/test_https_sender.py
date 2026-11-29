import asyncio
import base64
import hashlib
import importlib.util
import ipaddress
import json
import os
import socket
import tempfile
import threading
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from portable_context import client, client_credentials, client_oauth
from portable_context.capture import capture
from portable_context.core import Store


def tls_files(root):
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, 'localhost')])
    now = datetime.now(timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(subject).issuer_name(subject)
            .public_key(key.public_key()).serial_number(x509.random_serial_number())
            .not_valid_before(now - timedelta(hours=1)).not_valid_after(now + timedelta(hours=1))
            .add_extension(x509.SubjectAlternativeName([x509.IPAddress(ipaddress.ip_address('127.0.0.1'))]), False)
            .add_extension(x509.BasicConstraints(ca=True, path_length=None), True)
            .sign(key, hashes.SHA256()))
    crt, pem = root / 'cert.pem', root / 'key.pem'
    crt.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    pem.write_bytes(key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8,
                                      serialization.NoEncryption()))
    return crt, pem


@unittest.skipUnless(importlib.util.find_spec('mcp'), 'requires MCP client')
class HTTPSDelivery(unittest.IsolatedAsyncioTestCase):
    async def test_large_attachment_resume_and_repeat_over_tls(self):
        import uvicorn
        from portable_context.catalog import Catalog
        from portable_context.mcp_server import build_server
        from portable_context.workspace import Workspace

        with tempfile.TemporaryDirectory() as tmp, socket.socket() as sock:
            root = Path(tmp)
            profile, package = root / 'profile.json', root / 'package'
            original = root / 'sample.bin'
            original.write_bytes(os.urandom(12_800_000))
            sha = hashlib.sha256(original.read_bytes()).hexdigest()
            capture([dict(source='fixture', instance='local', conversation_id='test',
                          message_id='1', role='user', text='Keep this file',
                          attachments=[dict(path=str(original), name=original.name)])], package, [root])
            store = Store(root / 'memory')
            workspace = Workspace(store, [root / 'uploads'])
            identity = workspace.describe()['workspace_id']
            token = 'synthetic-private-test-access-token'
            crt, pem = tls_files(root)
            sock.bind(('127.0.0.1', 0))
            url = 'https://127.0.0.1:%s/mcp' % sock.getsockname()[1]
            from mcp.server.auth.provider import AccessToken
            from portable_context.oauth import OAuthConfig, http_app
            config = OAuthConfig(url.removesuffix('/mcp'), url, 'http://127.0.0.1:14112', 'owner')

            class FixtureVerifier:
                async def verify_token(self, candidate):
                    if candidate == token:
                        return AccessToken(token=token, client_id=client_oauth.CLIENT_ID, subject='owner',
                                           scopes=client_oauth.SCOPES.split(), resource=url)

            app = http_app(build_server(store, workspace.allowed_roots, oauth_config=config,
                                        token_verifier=FixtureVerifier()), config)
            sock.listen(128)
            server = uvicorn.Server(uvicorn.Config(app, ssl_certfile=str(crt), ssl_keyfile=str(pem),
                                                   log_level='critical'))
            thread = threading.Thread(target=server.run, kwargs={'sockets': [sock]}, daemon=True)
            thread.start()
            try:
                async with asyncio.timeout(180):
                    while not server.started:
                        self.assertTrue(thread.is_alive())
                        await asyncio.sleep(.05)
                    with (patch.dict(os.environ, SSL_CERT_FILE=str(crt), NO_PROXY='127.0.0.1'),
                          patch.object(client_credentials, 'cache_path', return_value=root/'oauth'/'cache'),
                          patch.object(client_oauth, 'browser_login', return_value=dict(access_token=token,
                                       refresh_token='test-refresh-token')) as login):
                        await client.connect(None, profile, url, identity)
                        self.assertEqual(login.call_args.args[2], client_oauth.SCOPES)
                        saved = profile.read_text()
                        self.assertNotIn(token, saved)
                        with self.assertRaisesRegex(ValueError, 'another memory'):
                            await client.connect(None, profile, url, 'wrong-identity')
                        self.assertEqual(saved, profile.read_text())
                        receipt = root/'last-delivery.json'
                        sent = []
                        interrupt = True
                        invoke = client.call
                        async def track(session, name, args=None):
                            nonlocal interrupt
                            reply = await invoke(session, name, args)
                            if name == 'upload_capture_chunks':
                                sent.extend((c['path'], c['offset']) for c in args['chunks'])
                                if interrupt:
                                    interrupt = False
                                    raise ValueError('simulated lost acknowledgement')
                            return reply
                        with patch.object(client, 'call', side_effect=track):
                            with self.assertRaisesRegex(ValueError, 'lost acknowledgement'):
                                await client.send(profile, package)
                            checkpoint = json.loads(receipt.read_text())
                            initial = set(sent)
                            sent.clear()
                            self.assertTrue(initial)
                            first = await client.send(profile, package, transport='https')
                            self.assertTrue(initial.isdisjoint(sent))
                            self.assertEqual(first['run_id'], checkpoint['run_id'])
                            self.assertEqual(first['remaining_transfers'], 0)
                            self.assertTrue(first['complete'])
                            sent.clear()
                            second = await client.send(profile, package)
                            self.assertFalse(sent)
                        self.assertNotEqual(second['run_id'], first['run_id'])
                        self.assertEqual(second['pass_messages'], dict(inserted=0, revised=0, unchanged=1))
                        file, = Catalog(store).files()
                        passport = Catalog(store).file(file['id'])
                        self.assertEqual(len(passport['occurrences']), 1)
                        self.assertEqual(len(passport['versions']), 1)
                        self.assertEqual(passport['versions'][0]['sha256'], sha)
                        async def read_back(session):
                            hasher = hashlib.sha256()
                            offset = 0
                            while True:
                                part = await client.call(session, 'read_file_bytes', dict(sha256=sha, offset=offset))
                                hasher.update(base64.b64decode(part['content_base64'], validate=True))
                                offset = part['next_offset']
                                if part['eof']:
                                    return offset, hasher.hexdigest()
                        self.assertEqual(await client_oauth.https_session(url, profile, read_back),
                                         (original.stat().st_size, sha))
            finally:
                server.should_exit = True
                await asyncio.to_thread(thread.join, 5)

    async def test_dual_profile_fails_closed_and_preserves_stdio(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            profile, package = root/'profile.json', root/'package'
            stdio = dict(command='existing-stdio-command', args=[])
            config = root/'client-https.json'
            endpoint = 'https://memory.example/mcp'
            config.write_text(json.dumps({'mcpServers': {'portable-context': {'url': endpoint}}}))
            profile.write_text(json.dumps(dict(workspace_id='owner', connection=stdio)))
            status = dict(workspace_id='owner', version='0.9.0')
            async def connected(url, path, operation, interactive=False):
                return await operation(None)
            capture([dict(source='fixture', instance='example', conversation_id='test', message_id='1',
                          role='user', text='Fixture')], package)
            with (patch.object(client_oauth, 'https_session', side_effect=connected),
                  patch.object(client, 'with_session', new_callable=AsyncMock) as local,
                  patch.object(client, 'call', new_callable=AsyncMock, return_value=status) as invoke):
                await client.connect(config, profile)
                self.assertEqual(json.loads(profile.read_text())['connection'], stdio)
                for wrong, message in [(dict(workspace_id='another'), 'different workspace'),
                                       (dict(status, connection=dict(authentication='oauth', scopes=['memory:read'])),
                                        'memory:write')]:
                    invoke.reset_mock()
                    invoke.return_value = wrong
                    with self.assertRaisesRegex(ValueError, message):
                        await client.send(profile, package)
                    invoke.assert_awaited_once_with(None, 'memory_status')
                    local.assert_not_awaited()
                await client.send(profile, package, transport='ssh')
                self.assertEqual(local.await_args.args[0], stdio)

    def test_token_refresh_rotation_and_revocation(self):
        url = 'https://memory.example/mcp'
        with tempfile.TemporaryDirectory() as tmp, patch.object(client_credentials, 'cache_path',
                  return_value=Path(tmp)/'oauth'/'cache'), patch('httpx2.Client') as http:
            login = client_oauth.Login(url, Path(tmp)/'profile')
            with self.assertRaisesRegex(ValueError, 'login required'):
                login.token()
            login.remember(dict(access_token='old', refresh_token='original', expires_in=0), {})
            api = http.return_value.__enter__.return_value
            api.get.return_value = Mock(status_code=200, json=lambda:dict(issuer=login.origin,
                                        authorization_endpoint=login.origin+'/auth', token_endpoint=login.origin+'/token'))
            api.post.return_value = Mock(status_code=200, json=lambda:dict(access_token='new', refresh_token='rotated'))
            self.assertEqual(login.token(), 'new')
            self.assertEqual(api.post.call_args.kwargs['data']['resource'], url)
            self.assertEqual(client_credentials.read(login.path)['refresh_token'], 'rotated')
            api.post.return_value = Mock(status_code=400)
            with self.assertRaisesRegex(ValueError, 'revoked'):
                login.token(rejected='new')
            self.assertEqual(api.post.call_args.kwargs['data']['refresh_token'], 'rotated')
