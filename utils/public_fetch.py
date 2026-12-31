"""Fetch public HTTP images without connecting to private network addresses."""
import ipaddress
import socket
from urllib.parse import urljoin, urlsplit

import aiohttp


class TemporaryFetchError(ValueError):
    """A public endpoint is temporarily unavailable or rate limited."""


def is_public(address):
    try:
        ip = ipaddress.ip_address(address.split('%', 1)[0])
        if isinstance(ip, ipaddress.IPv6Address) and ip.ipv4_mapped:
            ip = ip.ipv4_mapped
        return ip.is_global
    except ValueError:
        return False


def validate_url(url):
    try:
        parsed = urlsplit(url)
        if parsed.scheme not in ('http', 'https') or not parsed.hostname or parsed.username or parsed.password:
            raise ValueError('Enter a public HTTP or HTTPS URL.')
        host = parsed.hostname
        try:
            ipaddress.ip_address(host)
        except ValueError:
            pass
        else:
            if not is_public(host):
                raise ValueError('Private network addresses are not allowed.')
        # Accessing the port also validates it.
        parsed.port
    except ValueError as exc:
        raise ValueError('Enter a public HTTP or HTTPS URL.') from exc


class PublicResolver(aiohttp.abc.AbstractResolver):
    def __init__(self):
        self.delegate = aiohttp.resolver.DefaultResolver()

    async def resolve(self, host, port=0, family=socket.AF_UNSPEC):
        records = await self.delegate.resolve(host, port, family)
        if not records or any(not is_public(record['host']) for record in records):
            raise OSError('Host does not resolve exclusively to public addresses.')
        return records

    async def close(self):
        await self.delegate.close()


async def fetch_public(url, limit=8_000_000, user_agent=None, *, timeout_seconds=15):
    resolver = PublicResolver()
    timeout = aiohttp.ClientTimeout(total=timeout_seconds)
    try:
        async with aiohttp.ClientSession(connector=aiohttp.TCPConnector(resolver=resolver), timeout=timeout, trust_env=False) as session:
            for _ in range(4):
                validate_url(url)
                headers = {'User-Agent': user_agent} if user_agent else None
                async with session.get(url, allow_redirects=False, headers=headers) as response:
                    if response.status in (301, 302, 303, 307, 308):
                        location = response.headers.get('Location')
                        if not location:
                            raise ValueError('The image URL redirected without a destination.')
                        url = urljoin(url, location)
                        continue
                    if response.status == 429 or response.status >= 500:
                        raise TemporaryFetchError('The image could not be downloaded.')
                    if response.status >= 400:
                        raise ValueError('The image could not be downloaded.')
                    if response.content_length is not None and response.content_length > limit:
                        raise ValueError('The image is too large.')
                    data = bytearray()
                    async for chunk in response.content.iter_chunked(65536):
                        data.extend(chunk)
                        if len(data) > limit:
                            raise ValueError('The image is too large.')
                    return bytes(data)
    finally:
        await resolver.close()
    raise ValueError('The image URL redirected too many times.')
