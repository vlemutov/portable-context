"""Browser PKCE and renewable owner-local credentials for the capture client."""
import asyncio
import base64
import hashlib
import secrets
import time
import webbrowser
from http.server import BaseHTTPRequestHandler, HTTPServer
from urllib.parse import parse_qs, urlencode, urlsplit

from . import client_credentials
from .restic_backup import file_lock

CALLBACK = 'http://127.0.0.1:14881/callback'
SCOPES = 'openid offline_access memory:read memory:write'
CLIENT_ID = 'portable-context-desktop'


def resource_origin(resource):
    parsed = urlsplit(resource)
    if (parsed.scheme != 'https' or not parsed.hostname or parsed.username is not None
            or parsed.path != '/mcp' or resource != 'https://' + parsed.netloc + '/mcp'
            or any(c.isspace() or c == chr(92) for c in resource)):
        raise ValueError('Expected an HTTPS memory URL ending in /mcp')
    return 'https://' + parsed.netloc


def discover(client, origin):
    discovery = client.get(origin + '/.well-known/openid-configuration')
    if discovery.status_code != 200:
        raise ValueError('OAuth discovery failed (HTTP %s)' % discovery.status_code)
    metadata = discovery.json()
    if metadata.get('issuer') != origin or any(
        urlsplit(metadata[k])[:2] != urlsplit(origin)[:2] for k in ('authorization_endpoint', 'token_endpoint')
    ):
        raise ValueError('Unexpected OAuth issuer or endpoint in discovery')
    return metadata


def browser_login(origin, resource, scope, callback_url):
    import httpx2
    verifier = secrets.token_urlsafe(64)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b'=').decode()
    state = secrets.token_urlsafe(32)
    code = None

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass

        def do_GET(self):
            nonlocal code
            path = urlsplit(self.path)
            params = parse_qs(path.query)
            valid = (self.headers.get('Host') == urlsplit(callback_url).netloc and path.path == '/callback'
                     and params.get('state') == [state] and params.get('iss', [origin]) == [origin])
            if not valid:
                self.send_error(400)
                return
            code = params.get('code', [''])[0]
            self.send_response(200)
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Referrer-Policy', 'no-referrer')
            self.end_headers()
            self.wfile.write(b'Return to Portable Context.')

    client_id = CLIENT_ID
    with httpx2.Client(timeout=30, follow_redirects=False) as client:
        metadata = discover(client, origin)
        params = dict(response_type='code', client_id=client_id, redirect_uri=callback_url,
                               scope=scope,
                               resource=resource, state=state, code_challenge=challenge, code_challenge_method='S256')
        if 'offline_access' in scope.split():
            params['prompt'] = 'consent'
        query = urlencode(params)
        try:
            listener = HTTPServer(('127.0.0.1', urlsplit(callback_url).port), Handler)
        except OSError:
            raise ValueError('Cannot open the local OAuth callback port; finish other sign-ins and retry') from None
        with listener as callback:
            callback.timeout = 1
            if not webbrowser.open(metadata['authorization_endpoint'] + '?' + query):
                raise ValueError('Open the check from a desktop with a browser')
            deadline = time.monotonic() + 300
            while code is None and time.monotonic() < deadline:
                callback.handle_request()
        if not code:
            raise ValueError('OAuth login expired or was declined')
        token = client.post(metadata['token_endpoint'], data=dict(grant_type='authorization_code',
                            code=code, redirect_uri=callback_url, client_id=client_id,
                            code_verifier=verifier, resource=resource))
        if token.status_code != 200:
            raise ValueError('OAuth token exchange failed (HTTP %s)' % token.status_code)
        return token.json()



class Login:
    def __init__(self, resource, profile):
        self.origin = resource_origin(resource)
        self.resource = resource
        self.path = client_credentials.cache_path(resource, profile)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        self.tokens = {}

    def remember(self, reply, previous):
        access = reply.get('access_token')
        refresh = reply.get('refresh_token') or previous.get('refresh_token')
        scopes = set(reply.get('scope', SCOPES).split())
        if not {'memory:read', 'memory:write'} <= scopes or 'memory:admin' in scopes:
            raise ValueError('OAuth grant must include memory:read and memory:write without memory:admin')
        if not access or not refresh or reply.get('token_type', 'Bearer').lower() != 'bearer':
            raise ValueError('OAuth login requires a bearer token and offline_access; run connect again')
        self.tokens = dict(access_token=access, refresh_token=refresh,
                           expires_at=time.time() + int(reply.get('expires_in', 300)))
        client_credentials.save(self.path, self.tokens)

    def sign_in(self):
        with file_lock(self.path.with_suffix('.lock')):
            self.remember(browser_login(self.origin, self.resource, SCOPES, CALLBACK), {})

    def token(self, rejected=None):
        import httpx2
        def usable(tokens):
            return tokens.get('expires_at', 0) > time.time() + 15 and tokens.get('access_token') != rejected

        if usable(self.tokens):
            return self.tokens['access_token']
        with file_lock(self.path.with_suffix('.lock')):
            self.tokens = client_credentials.read(self.path)
            if usable(self.tokens):
                return self.tokens['access_token']
            if not self.tokens.get('refresh_token'):
                raise ValueError('OAuth login required; run connect for this HTTPS profile')
            with httpx2.Client(timeout=30, follow_redirects=False) as client:
                metadata = discover(client, self.origin)
                response = client.post(metadata['token_endpoint'], data=dict(grant_type='refresh_token',
                    client_id=CLIENT_ID, refresh_token=self.tokens['refresh_token'], resource=self.resource))
            if response.status_code in (400, 401, 403):
                raise ValueError('OAuth refresh declined or access revoked; run connect again')
            if response.status_code != 200:
                raise ValueError('OAuth refresh failed (HTTP %s); retry from the same profile' % response.status_code)
            self.remember(response.json(), self.tokens)
            return self.tokens['access_token']


async def https_session(resource, profile, operation, interactive=False):
    import httpx2
    from mcp import ClientSession
    from mcp.client.streamable_http import streamable_http_client

    login = Login(resource, profile)
    refresh_lock = asyncio.Lock()

    async def token_for_request(rejected=None):
        async with refresh_lock:
            return await asyncio.to_thread(login.token, rejected)

    class Bearer(httpx2.Auth):
        async def async_auth_flow(self, request):
            if str(request.url) != resource:
                raise ValueError('Unexpected capture endpoint')
            token = await token_for_request()
            request.headers['Authorization'] = 'Bearer ' + token
            response = yield request
            if response.status_code == 401:
                request.headers['Authorization'] = 'Bearer ' + await token_for_request(token)
                response = yield request
            if response.status_code == 401:
                raise ValueError('OAuth access rejected; run connect again')
            if response.status_code == 403:
                raise ValueError('Permission denied; check memory:read and memory:write')

    try:
        if interactive:
            await asyncio.to_thread(login.sign_in)
        await asyncio.to_thread(login.token)
        async with httpx2.AsyncClient(auth=Bearer(), timeout=httpx2.Timeout(600, connect=20)) as client:
            async with streamable_http_client(resource, http_client=client) as streams:
                async with ClientSession(streams[0], streams[1], read_timeout_seconds=60) as session:
                    await session.initialize()
                    return await operation(session)
    except Exception as error:
        # Task groups wrap both transport and application errors on exit.
        while isinstance(error, BaseExceptionGroup):
            error = error.exceptions[0]
        if isinstance(error, ValueError):
            raise error from None
        if isinstance(error, (httpx2.RequestError, TimeoutError)):
            raise ValueError('HTTPS memory unreachable; check the network or VPN exit and retry') from None
        raise ValueError('HTTPS MCP session failed; check endpoint, network and authorization, then retry') from None
