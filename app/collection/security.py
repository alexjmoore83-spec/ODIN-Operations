"""
Security Module for Collection Layer: SSRF Protection, Connection Pinning,
Safe XML Parsing, and URL Sanitization.

Enforces:
1. Scheme validation (only HTTP/HTTPS; strict rejection of file://, ftp://, data:, etc.)
2. Userinfo rejection (embedded user:pass@host forbidden)
3. IP destination validation (strict rejection of loopback, private RFC1918/4193, link-local,
   cloud metadata 169.254.169.254, IPv4-mapped IPv6, multicast, and broadcast addresses)
4. Connection pinning to validated IPs to prevent DNS rebinding attacks
5. Manual redirect loop with destination revalidation and sensitive header stripping
6. Response size caps (reading MAX_RESPONSE_BYTES + 1 to detect and reject oversized payloads)
7. Hardened XML safety validation preventing entity expansion (Billion Laughs), external DTDs,
   and deep nesting attacks via standard library expat
"""

import ipaddress
import re
import socket
import ssl
import urllib.parse
from typing import Dict, Any, List, Optional, Set, Tuple
import urllib3.connection

from app.core.logging import get_logger

logger = get_logger("collection.security")

# ---------------------------------------------------------------------------
# Security Limits and Constants
# ---------------------------------------------------------------------------

DEFAULT_MAX_RESPONSE_BYTES = 5 * 1024 * 1024  # 5 MB
MAX_RESPONSE_BYTES = DEFAULT_MAX_RESPONSE_BYTES
DEFAULT_MAX_REDIRECTS = 3
DEFAULT_CONNECT_TIMEOUT = 5.0
DEFAULT_READ_TIMEOUT = 8.0
MAX_XML_DEPTH = 30
MAX_XML_ELEMENTS = 25_000

ALLOWED_SCHEMES: Set[str] = {"http", "https"}
PROHIBITED_SCHEMES: Set[str] = {
    "file", "ftp", "gopher", "data", "blob", "javascript",
    "mailto", "ldap", "dict", "jar", "netdoc", "sftp", "tftp",
}

# Known Cloud Metadata and Link-Local Network Targets
CLOUD_METADATA_IPS = {
    ipaddress.ip_address("169.254.169.254"),          # AWS, GCP, Azure, OpenStack IMDS
    ipaddress.ip_address("fd00:ec2::254"),           # AWS IMDSv6
}

PROHIBITED_HOSTNAMES = {
    "localhost",
    "localhost.localdomain",
    "metadata.google.internal",
    "instance-data",
}

ALLOWED_PORTS = {80, 443, 8080, 8443}

# Request headers that may be forwarded when a redirect crosses to a different host.
# Everything else (Authorization, Cookie, API-key headers, custom tokens, ...) is dropped.
CROSS_HOST_SAFE_HEADERS = {"user-agent", "accept", "accept-language", "accept-encoding"}


# ---------------------------------------------------------------------------
# Custom Security Exceptions
# ---------------------------------------------------------------------------

class SSRFSecurityError(ValueError):
    """Raised when a URL or resolved destination IP violates SSRF policy."""
    pass


class OversizedResponseError(ValueError):
    """Raised when an HTTP response exceeds the maximum allowed payload size."""
    pass


class RedirectSecurityError(ValueError):
    """Raised when an HTTP redirect is prohibited or exceeds hop limits."""
    pass


class XMLSecurityError(ValueError):
    """Raised when an XML payload violates security structure or entity rules."""
    pass


class MalformedXMLError(XMLSecurityError):
    """Raised when an XML payload is syntactically malformed (not an attack signature by itself)."""
    pass


class UnauthorizedCollectionError(PermissionError):
    """Raised when collection is attempted without validated operator authorization."""
    pass


# ---------------------------------------------------------------------------
# URL & IP Validation
# ---------------------------------------------------------------------------

def sanitize_url(url: Optional[str]) -> str:
    """
    Sanitize a URL for safe logging and error reporting.
    Removes query parameters and embedded user credentials.
    """
    if not url:
        return ""
    try:
        parsed = urllib.parse.urlsplit(str(url).strip())
        hostname = parsed.hostname or "unknown-host"
        port_part = f":{parsed.port}" if parsed.port and parsed.port not in (80, 443) else ""
        path = parsed.path or "/"
        scheme = parsed.scheme or "http"
        return f"{scheme}://{hostname}{port_part}{path}"
    except Exception:
        # Fallback regex redaction if parsing fails
        clean = re.sub(r"://([^:/@\s]+):([^@\s]+)@", "://[REDACTED_USER]:[REDACTED_PASS]@", str(url))
        return re.sub(r"\?[^\s#]*", "?[REDACTED_QUERY]", clean)


def validate_ip_address(ip_obj: str | ipaddress.IPv4Address | ipaddress.IPv6Address) -> None:
    """
    Verify that an IP address is a safe, publicly routable destination.
    Rejects loopback, private networks, link-local, multicast, cloud metadata,
    and IPv4-mapped IPv6 representations of prohibited addresses.
    """
    if isinstance(ip_obj, str):
        try:
            ip_obj = ipaddress.ip_address(ip_obj.strip())
        except ValueError as e:
            raise SSRFSecurityError(f"Invalid IP address format: {e}") from e

    # Unpack IPv4-mapped IPv6 (e.g. ::ffff:127.0.0.1)
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        return validate_ip_address(ip_obj.ipv4_mapped)

    # 1. Cloud Metadata Direct Match
    if ip_obj in CLOUD_METADATA_IPS:
        raise SSRFSecurityError(f"Access to cloud metadata endpoint ({ip_obj}) is strictly prohibited")

    # 2. Loopback Addresses (127.0.0.0/8, ::1)
    if ip_obj.is_loopback:
        raise SSRFSecurityError(f"Loopback destination ({ip_obj}) is prohibited")

    # 3. Private RFC 1918 / RFC 4193 Networks
    if ip_obj.is_private:
        raise SSRFSecurityError(f"Private network destination ({ip_obj}) is prohibited")

    # 4. Link-Local (169.254.0.0/16, fe80::/10)
    if ip_obj.is_link_local:
        raise SSRFSecurityError(f"Link-local destination ({ip_obj}) is prohibited")

    # 5. Multicast (224.0.0.0/4, ff00::/8)
    if ip_obj.is_multicast:
        raise SSRFSecurityError(f"Multicast destination ({ip_obj}) is prohibited")

    # 6. Unspecified (0.0.0.0, ::)
    if ip_obj.is_unspecified:
        raise SSRFSecurityError(f"Unspecified destination ({ip_obj}) is prohibited")

    # 7. Reserved
    if ip_obj.is_reserved:
        raise SSRFSecurityError(f"Reserved network destination ({ip_obj}) is prohibited")

    # 8. Carrier-Grade NAT (100.64.0.0/10)
    if isinstance(ip_obj, ipaddress.IPv4Address):
        cgnat = ipaddress.ip_network("100.64.0.0/10")
        if ip_obj in cgnat:
            raise SSRFSecurityError(f"Shared address space / CGNAT destination ({ip_obj}) is prohibited")


def validate_destination_url(
    url: str,
    resolve_dns: bool = True,
    allowed_domains: Optional[Set[str]] = None,
) -> Tuple[urllib.parse.SplitResult, List[str]]:
    """
    Comprehensive validation of an outbound destination URL.
    Returns:
        (parsed_split_result, list_of_validated_ip_strings)
    """
    if not url or not isinstance(url, str):
        raise SSRFSecurityError("URL must be a non-empty string")

    raw_clean = url.strip()
    try:
        parsed = urllib.parse.urlsplit(raw_clean)
    except Exception as e:
        raise SSRFSecurityError(f"Malformed URL structure: {e}")

    scheme = (parsed.scheme or "").lower()
    if scheme not in ALLOWED_SCHEMES:
        raise SSRFSecurityError(
            f"Unsupported or prohibited URL scheme '{scheme}'. Only HTTP(S) URLs are permitted."
        )

    # Userinfo / Embedded Credentials Check
    if parsed.username or parsed.password or "@" in parsed.netloc:
        raise SSRFSecurityError("URLs containing embedded credentials (userinfo) are strictly prohibited")

    hostname = (parsed.hostname or "").lower().strip()
    if not hostname:
        raise SSRFSecurityError("URL does not contain a valid hostname")

    # Prohibited Hostname String Checks
    if hostname in PROHIBITED_HOSTNAMES or hostname.endswith(".localhost"):
        raise SSRFSecurityError(f"Prohibited destination hostname: '{hostname}'")

    # Domain Allowlist Check (if constrained)
    if allowed_domains is not None:
        if hostname not in allowed_domains:
            raise SSRFSecurityError(
                f"Destination domain '{hostname}' is not in the approved domain allowlist"
            )

    # Port Validation
    port = parsed.port or (443 if scheme == "https" else 80)
    if port not in ALLOWED_PORTS:
        raise SSRFSecurityError(f"Port {port} is not an authorized public HTTP(S) port")

    validated_ips: List[str] = []
    if resolve_dns:
        # Check if hostname is already a direct IP literal
        try:
            direct_ip = ipaddress.ip_address(hostname)
            validate_ip_address(direct_ip)
            validated_ips.append(str(direct_ip))
        except ValueError:
            # Resolving hostname via DNS
            try:
                addr_info = socket.getaddrinfo(
                    hostname,
                    port,
                    family=socket.AF_UNSPEC,
                    type=socket.SOCK_STREAM,
                )
            except socket.gaierror as dns_err:
                raise SSRFSecurityError(f"DNS resolution failed for '{hostname}': {dns_err}")

            if not addr_info:
                raise SSRFSecurityError(f"No IP addresses resolved for hostname '{hostname}'")

            for item in addr_info:
                sockaddr = item[4]
                ip_str = sockaddr[0]
                try:
                    ip_obj = ipaddress.ip_address(ip_str)
                    validate_ip_address(ip_obj)
                    if ip_str not in validated_ips:
                        validated_ips.append(ip_str)
                except ValueError as val_err:
                    raise SSRFSecurityError(f"Invalid resolved IP '{ip_str}': {val_err}")

    return parsed, validated_ips


def _create_pinned_connection(
    scheme: str,
    pinned_ip: str,
    port: int,
    target_host: str,
    ssl_context: ssl.SSLContext,
    timeout: float,
):
    """Factory for connection-pinned HTTP/HTTPS connections."""
    if scheme == "https":
        return urllib3.connection.HTTPSConnection(
            host=pinned_ip,
            port=port,
            server_hostname=target_host,
            assert_hostname=target_host,
            ssl_context=ssl_context,
            timeout=timeout,
        )
    return urllib3.connection.HTTPConnection(
        host=pinned_ip,
        port=port,
        timeout=timeout,
    )


class HTTPStatusError(ConnectionError):
    """Non-success HTTP status from a provider endpoint (keeps the numeric status for policy decisions)."""

    def __init__(self, status: int, message: str):
        super().__init__(message)
        self.status = status


def safe_http_get(
    url: str,
    headers: Optional[Dict[str, str]] = None,
    timeout: float = DEFAULT_READ_TIMEOUT,
    max_redirects: int = DEFAULT_MAX_REDIRECTS,
    max_bytes: int = DEFAULT_MAX_RESPONSE_BYTES,
    allowed_domains: Optional[Set[str]] = None,
) -> bytes:
    """
    Secure HTTP GET implementation with:
    - Centralized destination URL and IP validation
    - Connection pinning to validated IPs to eliminate DNS rebinding
    - Strict TLS SNI and certificate verification
    - Manual redirect loop with target revalidation
    - Response size limit (MAX_RESPONSE_BYTES + 1)
    - URL sanitization in all logs and exception messages
    """
    current_url = url.strip()
    redirect_count = 0
    current_headers = dict(headers or {})

    ssl_context = ssl.create_default_context()
    try:
        import certifi
        ssl_context.load_verify_locations(cafile=certifi.where())
    except Exception:
        pass

    while True:
        try:
            parsed, validated_ips = validate_destination_url(
                current_url,
                resolve_dns=True,
                allowed_domains=allowed_domains,
            )
        except SSRFSecurityError:
            raise
        except Exception as e:
            raise SSRFSecurityError(f"Destination validation error: {e}")

        pinned_ip = validated_ips[0]
        port = parsed.port or (443 if parsed.scheme == "https" else 80)
        target_host = parsed.hostname

        # Connection pinning: TCP connects to pinned_ip, TLS verifies target_host
        try:
            conn = _create_pinned_connection(
                scheme=parsed.scheme,
                pinned_ip=pinned_ip,
                port=port,
                target_host=target_host,
                ssl_context=ssl_context,
                timeout=timeout,
            )
        except Exception as conn_err:
            sanitized = sanitize_url(current_url)
            raise ConnectionError(f"Failed to initialize connection to {sanitized}: {conn_err}")

        # Construct request path
        path_and_query = parsed.path or "/"
        if parsed.query:
            path_and_query += f"?{parsed.query}"

        # Standard headers
        req_headers = dict(current_headers)
        req_headers["Host"] = target_host
        if "User-Agent" not in req_headers:
            req_headers["User-Agent"] = "ODINOperations/1.0 (OSINT Collection)"

        # Ask for an uncompressed body so the byte cap applies to what we actually parse.
        req_headers.setdefault("Accept-Encoding", "identity")

        try:
            # preload_content=False: urllib3 2.x otherwise reads AND decompresses the entire body
            # into memory inside getresponse(), before any size limit can be applied.
            conn.request(
                "GET",
                path_and_query,
                headers=req_headers,
                preload_content=False,
                decode_content=False,
            )
            resp = conn.getresponse()
        except Exception as req_err:
            conn.close()
            sanitized = sanitize_url(current_url)
            raise ConnectionError(f"Request failed for {sanitized}: {req_err}")

        status = resp.status

        # Handle Redirects (301, 302, 303, 307, 308)
        if status in (301, 302, 303, 307, 308):
            conn.close()
            redirect_count += 1
            if redirect_count > max_redirects:
                raise RedirectSecurityError(
                    f"Maximum redirect limit ({max_redirects}) exceeded for {sanitize_url(url)}"
                )

            location = resp.getheader("Location")
            if not location:
                raise RedirectSecurityError("Redirect response missing Location header")

            next_url = urllib.parse.urljoin(current_url, location)
            next_parsed = urllib.parse.urlsplit(next_url)

            # Never follow an https -> http downgrade (would expose request/response in cleartext).
            if (parsed.scheme or "").lower() == "https" and (next_parsed.scheme or "").lower() != "https":
                raise RedirectSecurityError(
                    f"Redirect scheme downgrade refused: {sanitize_url(current_url)} -> {sanitize_url(next_url)}"
                )

            # Across host changes forward only a small safelist of non-sensitive headers.
            if (next_parsed.hostname or "").lower() != (parsed.hostname or "").lower():
                current_headers = {
                    k: v for k, v in current_headers.items() if k.lower() in CROSS_HOST_SAFE_HEADERS
                }

            current_url = next_url
            continue

        # Handle HTTP Errors
        if status >= 400:
            conn.close()
            sanitized = sanitize_url(current_url)
            raise HTTPStatusError(status, f"HTTP {status} returned by {sanitized}")

        # Stream the body in bounded chunks; abort as soon as the cap is exceeded.
        try:
            data = _read_capped_body(resp, max_bytes, current_url)
        except OversizedResponseError:
            raise
        except Exception as read_err:
            sanitized = sanitize_url(current_url)
            raise ConnectionError(f"Failed to read response from {sanitized}: {read_err}")
        finally:
            conn.close()

        return data


_READ_CHUNK_BYTES = 64 * 1024


def _read_capped_body(resp: Any, max_bytes: int, current_url: str) -> bytes:
    """Read a raw (undecoded) body with a hard cap, then safely decode gzip/deflate with the same cap."""
    chunks: List[bytes] = []
    total = 0
    while True:
        chunk = resp.read(_READ_CHUNK_BYTES)
        if not chunk or not isinstance(chunk, (bytes, bytearray)):
            break
        chunks.append(bytes(chunk))
        total += len(chunk)
        if total > max_bytes:
            raise OversizedResponseError(
                f"Response from {sanitize_url(current_url)} exceeded maximum allowed payload size ({max_bytes} bytes)"
            )
    raw = b"".join(chunks)

    encoding = ""
    try:
        getheader = getattr(resp, "getheader", None)
        if callable(getheader):
            value = getheader("Content-Encoding", "")
            encoding = value.strip().lower() if isinstance(value, str) else ""
    except Exception:
        encoding = ""

    if encoding in ("", "identity"):
        return raw
    if encoding in ("gzip", "x-gzip", "deflate"):
        import zlib

        wbits = 16 + zlib.MAX_WBITS if "gzip" in encoding else zlib.MAX_WBITS
        try:
            decomp = zlib.decompressobj(wbits)
            out = decomp.decompress(raw, max_bytes + 1)
        except zlib.error:
            # Some servers send raw deflate without zlib header.
            decomp = zlib.decompressobj(-zlib.MAX_WBITS)
            out = decomp.decompress(raw, max_bytes + 1)
        if len(out) > max_bytes or decomp.unconsumed_tail:
            raise OversizedResponseError(
                f"Decompressed response from {sanitize_url(current_url)} exceeded maximum allowed size ({max_bytes} bytes)"
            )
        return out
    raise ConnectionError(
        f"Unsupported Content-Encoding '{encoding}' from {sanitize_url(current_url)}"
    )


# ---------------------------------------------------------------------------
# Hardened XML Parser & Security Validator
# ---------------------------------------------------------------------------

def validate_xml_safety(
    xml_bytes: bytes,
    max_depth: int = MAX_XML_DEPTH,
    max_elements: int = MAX_XML_ELEMENTS,
) -> bool:
    """
    Validates XML bytes against structural and entity-expansion threats
    using Python standard library xml.parsers.expat.
    Rejects:
    - Internal DTD subsets with entity definitions (Billion Laughs / quadratic blowup)
    - External entity declarations (XXE)
    - Deep element nesting exceeding max_depth
    - Excessive element counts exceeding max_elements
    """
    import xml.parsers.expat as expat

    p = expat.ParserCreate()
    depth = 0
    count = 0

    def start_doctype(name, system_id, public_id, has_internal_subset):
        if has_internal_subset or system_id or public_id:
            raise XMLSecurityError(
                f"XML DOCTYPE declarations with entity subsets or external references are forbidden: '{name}'"
            )

    def entity_decl(entityName, is_parameter_entity, value, base, systemId, publicId, notationName):
        raise XMLSecurityError(f"XML Entity declarations are forbidden: '{entityName}'")

    def external_ref(*args):
        raise XMLSecurityError("External entity references are strictly forbidden")

    def start_element(name, attrs):
        nonlocal depth, count
        depth += 1
        count += 1
        if depth > max_depth:
            raise XMLSecurityError(
                f"XML nesting depth limit exceeded ({depth} > {max_depth})"
            )
        if count > max_elements:
            raise XMLSecurityError(
                f"XML element count limit exceeded ({count} > {max_elements})"
            )

    def end_element(name):
        nonlocal depth
        depth -= 1

    p.StartDoctypeDeclHandler = start_doctype
    p.EntityDeclHandler = entity_decl
    p.ExternalEntityRefHandler = external_ref
    p.StartElementHandler = start_element
    p.EndElementHandler = end_element

    try:
        p.Parse(xml_bytes, True)
    except expat.ExpatError as expat_err:
        raise MalformedXMLError(f"Malformed XML syntax: {expat_err}")
    except XMLSecurityError:
        raise
    except Exception as e:
        raise XMLSecurityError(f"XML security validation error: {e}")

    return True


def parse_xml_safely(xml_bytes: bytes):
    """
    Validate ``xml_bytes`` with :func:`validate_xml_safety` and only then parse it with
    ElementTree. Raises MalformedXMLError for syntax errors and XMLSecurityError for
    entity/DTD/depth violations, so callers can treat the two differently.
    """
    import xml.etree.ElementTree as ET

    validate_xml_safety(xml_bytes)
    try:
        return ET.fromstring(xml_bytes)
    except ET.ParseError as pe:
        raise MalformedXMLError(f"Malformed XML syntax: {pe}")
