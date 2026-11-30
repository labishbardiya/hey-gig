"""Allowlisted, read-only access to an administrator-configured AnythingMCP server."""

import asyncio
import json
import os
import re
import time
from threading import Lock
from urllib.parse import urlsplit

from gig.provider_setup import read_private_value

ANYTHING_SETUP = 'https://anythingmcp.com/guides/getting-started'
_TOOL_NAME = re.compile(r'[A-Za-z0-9_.-]{1,120}')
_TIMEOUT = 4
_CACHE_SECONDS = 20


def endpoint(value):
    """Keep gateway credentials on the configured origin."""
    try:
        parsed = urlsplit(value)
        if (parsed.hostname and parsed.username is None and parsed.password is None
                and not parsed.query and not parsed.fragment
                and (parsed.scheme == 'https' or
                     parsed.scheme == 'http' and parsed.hostname in {'localhost', '127.0.0.1', '::1'})):
            return value
    except ValueError:
        pass
    return None


SPOTIFY_TOOL = 'spotify_start_playback'
SPOTIFY_SETUP = 'https://anythingmcp.com/guides/spotify-to-mcp'


def spotify_uri(media):
    value = media.strip()
    match = re.fullmatch(r'(?:spotify:playlist:|https://open\.spotify\.com/playlist/)([A-Za-z0-9]{22})(?:\?[^\s]*)?', value)
    if not match:
        raise ValueError('Provide a Spotify playlist link or URI.')
    return 'spotify:playlist:' + match[1]


class ConnectorGateway:
    def __init__(self):
        self._snapshot = None
        self._tools = {}
        self._expires = 0
        self._lock = Lock()

    def configuration(self):
        url = endpoint(os.environ.get('GIG_ANYTHINGMCP_URL', ''))
        key = os.environ.get('GIG_ANYTHINGMCP_TOKEN') or read_private_value('anythingmcp-token')
        names = {name.strip() for name in os.environ.get('GIG_ANYTHINGMCP_READ_TOOLS', '').split(',')
                 if _TOOL_NAME.fullmatch(name.strip())}
        return url, key, names

    @staticmethod
    def _client(url, key):
        import httpx
        from fastmcp import Client
        from fastmcp.client.transports import StreamableHttpTransport

        def client_factory(**kwargs):
            kwargs.update(follow_redirects=False, trust_env=False)
            return httpx.AsyncClient(**kwargs)

        transport = StreamableHttpTransport(url, headers={'Authorization': f'Bearer {key}'},
                                            httpx_client_factory=client_factory)
        return Client(transport, timeout=_TIMEOUT, init_timeout=_TIMEOUT)

    @staticmethod
    async def _allowed(client, names):
        return {tool.name: tool for tool in await client.list_tools(max_pages=5)
                if tool.name in names and tool.annotations and tool.annotations.readOnlyHint is True
                and tool.annotations.destructiveHint is not True}

    def status(self, *, refresh=False):
        url, key, names = self.configuration()
        settings = endpoint(os.environ.get('GIG_ANYTHINGMCP_SETUP_URL', '')) or ANYTHING_SETUP
        entry = {'id': 'anythingmcp', 'label': 'AnythingMCP',
                 'description': 'Explore APIs and tools from your configured AnythingMCP gateway.',
                 'ready': False, 'status': 'needs_setup', 'setup_url': settings, 'tools': []}
        if not (url and key and names):
            entry['reason'] = 'Configure a gateway address, scoped token, and approved read tools on the backend.'
            return entry

        async def discover():
            async with self._client(url, key) as client:
                return await self._allowed(client, names)

        with self._lock:
            fingerprint = (url, key, frozenset(names), settings)
            if not refresh and time.monotonic() < self._expires and self._snapshot[0] == fingerprint:
                return self._snapshot[1]
            self._tools = {}
            try:
                tools = asyncio.run(asyncio.wait_for(discover(), timeout=_TIMEOUT))
                if tools:
                    self._tools = tools
                    entry.update(ready=True, status='ready', tools=[
                        {'name': name, 'description': (tool.description or '')[:160],
                         'inputs': list(tool.inputSchema.get('properties', {}))[:12],
                         'required': tool.inputSchema.get('required', [])[:12]}
                        for name, tool in sorted(tools.items())
                    ])
                else:
                    entry['reason'] = 'The gateway exposes no matching tools marked read-only.'
            except Exception:
                entry.update(status='unavailable', reason='The configured gateway did not respond or rejected access.')
            self._snapshot = (fingerprint, entry)
            self._expires = time.monotonic() + _CACHE_SECONDS
            return entry

    @staticmethod
    def _accepts_inputs(schema, arguments):
        from jsonschema import Draft202012Validator
        from referencing import Registry
        from referencing.exceptions import Unresolvable

        if not isinstance(arguments, dict):
            return False
        try:
            # Tools may use local schema references. Never retrieve external schemas.
            return Draft202012Validator(schema, registry=Registry()).is_valid(arguments)
        except (TypeError, ValueError, Unresolvable):
            return False

    def accepts(self, tool_name, arguments):
        if not self.status()['ready']:
            return False
        tool = self._tools.get(tool_name)
        return tool is not None and self._accepts_inputs(tool.inputSchema, arguments)

    def spotify_status(self):
        url, key, _ = self.configuration()
        if not url or not key or os.environ.get('GIG_SPOTIFY_PLAYBACK') != '1':
            return 'needs_setup', 'Connect Spotify in the gateway and enable Spotify playback on the backend.'
        try:
            if asyncio.run(self._spotify(url, key)):
                return 'ready', ''
        except Exception:
            pass
        return 'unavailable', 'The gateway did not confirm access to Spotify playback.'

    async def _spotify(self, url, key, arguments=None):
        async def request():
            async with self._client(url, key) as client:
                tools = await client.list_tools(max_pages=5)
                tool = next((item for item in tools if item.name == SPOTIFY_TOOL), None)
                if tool is None:
                    return False
                if arguments is None:
                    return True
                if not self._accepts_inputs(tool.inputSchema, arguments):
                    raise ValueError('The Spotify connector does not accept this playlist input.')
                result = await client.call_tool(SPOTIFY_TOOL, arguments)
                return not result.is_error
        return await asyncio.wait_for(request(), timeout=_TIMEOUT)

    def play_spotify(self, media):
        arguments = {'context_uri': spotify_uri(media)}
        url, key, _ = self.configuration()
        if not url or not key or os.environ.get('GIG_SPOTIFY_PLAYBACK') != '1':
            raise ValueError('Connect Spotify first.')
        try:
            succeeded = asyncio.run(self._spotify(url, key, arguments))
        except Exception as error:
            raise ValueError('Spotify did not confirm playback. Check your player before retrying.') from error
        if not succeeded:
            raise ValueError('Spotify rejected playback. Check Premium access and open Spotify on your player.')

    def run(self, tool_name, arguments):
        """Recheck the allowlist and the remote schema in the execution session."""
        if not isinstance(tool_name, str) or not isinstance(arguments, dict):
            raise ValueError('Choose an approved read-only tool and provide its inputs.')
        if len(json.dumps(arguments, ensure_ascii=False)) > 3500:
            raise ValueError('The connector input is too large.')
        url, key, names = self.configuration()
        if not url or not key or tool_name not in names:
            raise ValueError('This AnythingMCP tool is not enabled for Hey GIG.')

        async def call():
            async with self._client(url, key) as client:
                tools = await self._allowed(client, names)
                if tool_name not in tools:
                    raise ValueError('The gateway no longer exposes this as a read-only tool.')
                if not self._accepts_inputs(tools[tool_name].inputSchema, arguments):
                    raise ValueError('The connector tool inputs do not match its schema.')
                result = await client.call_tool(tool_name, arguments)
                return result.structured_content if result.structured_content is not None else [
                    item.text for item in result.content if getattr(item, 'type', None) == 'text'
                ]

        try:
            return asyncio.run(asyncio.wait_for(call(), timeout=_TIMEOUT))
        except ValueError:
            raise
        except Exception:
            raise ValueError('The AnythingMCP read request did not complete.') from None
