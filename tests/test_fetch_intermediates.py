"""Tests for fetching a missing intermediate certificate, as a browser would.

Each test builds a small certificate authority in memory (a root, an
intermediate, a server certificate) and runs a local HTTPS server that sends
only its own certificate, as house.mi.gov and ilga.gov do. The intermediate
is served over plain HTTP from the address the server certificate names.
Nothing leaves this machine.
"""

import datetime
import ssl
import threading
import urllib.error
from dataclasses import dataclass, field
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.x509.oid import AuthorityInformationAccessOID, NameOID

from ingest import fetch

NOW = datetime.datetime.now(datetime.UTC)


def name(common_name: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, common_name)])


@dataclass
class Issued:
    certificate: x509.Certificate
    key: ec.EllipticCurvePrivateKey


def issue(
    subject: str,
    issuer: Issued | None = None,
    *,
    ca: bool = False,
    dns: str | None = None,
    issuer_url: str | None = None,
) -> Issued:
    """Make a certificate for subject, signed by issuer (or by itself)."""
    key = ec.generate_private_key(ec.SECP256R1())
    builder = (
        x509.CertificateBuilder()
        .subject_name(name(subject))
        .issuer_name(issuer.certificate.subject if issuer else name(subject))
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(NOW - datetime.timedelta(days=1))
        .not_valid_after(NOW + datetime.timedelta(days=30))
        .add_extension(x509.BasicConstraints(ca=ca, path_length=None), critical=True)
    )
    if ca:
        builder = builder.add_extension(
            x509.KeyUsage(
                digital_signature=True,
                content_commitment=False,
                key_encipherment=False,
                data_encipherment=False,
                key_agreement=False,
                key_cert_sign=True,
                crl_sign=True,
                encipher_only=False,
                decipher_only=False,
            ),
            critical=True,
        )
    if dns:
        builder = builder.add_extension(
            x509.SubjectAlternativeName([x509.DNSName(dns)]), critical=False
        )
    if issuer_url:
        builder = builder.add_extension(
            x509.AuthorityInformationAccess(
                [
                    x509.AccessDescription(
                        AuthorityInformationAccessOID.CA_ISSUERS,
                        x509.UniformResourceIdentifier(issuer_url),
                    )
                ]
            ),
            critical=False,
        )
    # Subject and authority key identifiers, as real CAs set them, so the
    # strict checks of the default context are met.
    builder = builder.add_extension(
        x509.SubjectKeyIdentifier.from_public_key(key.public_key()), critical=False
    )
    signer = issuer.key if issuer else key
    builder = builder.add_extension(
        x509.AuthorityKeyIdentifier.from_issuer_public_key(signer.public_key()),
        critical=False,
    )
    return Issued(builder.sign(signer, hashes.SHA256()), key)


def der(issued: Issued) -> bytes:
    return issued.certificate.public_bytes(serialization.Encoding.DER)


def pem(issued: Issued) -> bytes:
    return issued.certificate.public_bytes(serialization.Encoding.PEM)


def serve(server: ThreadingHTTPServer):
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server


class Quiet(BaseHTTPRequestHandler):
    def log_message(self, format, *args):
        pass  # keep test output quiet


@dataclass
class CertificateHost:
    """A plain HTTP server publishing certificates, as a CA's issuer address does."""

    files: dict[str, bytes] = field(default_factory=dict)
    asked: list[str] = field(default_factory=list)
    server: ThreadingHTTPServer | None = None

    def url(self, path: str) -> str:
        assert self.server is not None
        return f"http://127.0.0.1:{self.server.server_address[1]}{path}"


@pytest.fixture
def certificate_host():
    host = CertificateHost()

    class Handler(Quiet):
        def do_GET(self):
            host.asked.append(self.path)
            body = host.files.get(self.path)
            self.send_response(200 if body else 404)
            self.send_header("Content-Length", str(len(body or b"")))
            self.end_headers()
            self.wfile.write(body or b"")

    host.server = serve(ThreadingHTTPServer(("127.0.0.1", 0), Handler))
    yield host
    host.server.shutdown()
    host.server.server_close()


@pytest.fixture
def https_site(tmp_path: Path):
    """Start local HTTPS servers sending only their own certificate. Returns a starter."""
    servers = []

    def start(leaf: Issued) -> str:
        cert_file, key_file = tmp_path / "leaf.pem", tmp_path / "leaf.key"
        cert_file.write_bytes(pem(leaf))  # the server's own certificate, no chain
        key_file.write_bytes(
            leaf.key.private_bytes(
                serialization.Encoding.PEM,
                serialization.PrivateFormat.PKCS8,
                serialization.NoEncryption(),
            )
        )
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(cert_file, key_file)

        class Handler(Quiet):
            def do_GET(self):
                self.send_response(200)
                self.send_header("Content-Length", "2")
                self.end_headers()
                self.wfile.write(b"ok")

        server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.socket = context.wrap_socket(server.socket, server_side=True)
        servers.append(serve(server))
        return f"https://localhost:{server.server_address[1]}/robots.txt"

    yield start
    for server in servers:
        server.shutdown()
        server.server_close()


@pytest.fixture
def root(monkeypatch) -> Issued:
    """The one root every download trusts in these tests, in place of certifi's."""
    issued = issue("Test Root", ca=True)
    trusted = ssl.create_default_context(cadata=pem(issued).decode())
    monkeypatch.setattr(fetch, "TLS_CONTEXT", trusted)
    monkeypatch.setattr(fetch, "INTERMEDIATES", fetch.Intermediates(roots=trusted))
    return issued


@pytest.fixture
def warnings(caplog):
    caplog.set_level("WARNING", logger="ingest.fetch")
    return caplog


def site_missing_its_intermediate(root, certificate_host, intermediate=None):
    """A server certificate whose issuer is published at the certificate host."""
    intermediate = intermediate or issue("Test Intermediate", root, ca=True)
    certificate_host.files["/intermediate.crt"] = der(intermediate)
    return issue(
        "localhost",
        intermediate,
        dns="localhost",
        issuer_url=certificate_host.url("/intermediate.crt"),
    )


def test_a_server_missing_its_intermediate_is_read_once_it_is_fetched(
    root, certificate_host, https_site, warnings
):
    url = https_site(site_missing_its_intermediate(root, certificate_host))

    assert fetch.read_url(url, timeout=5).body == b"ok"
    assert certificate_host.asked == ["/intermediate.crt"]
    assert (
        "localhost sends no intermediate; using CN=Test Intermediate" in warnings.text
    )


def test_the_fetched_intermediate_is_kept_for_the_rest_of_the_run(
    root, certificate_host, https_site
):
    url = https_site(site_missing_its_intermediate(root, certificate_host))

    fetch.read_url(url, timeout=5)
    fetch.read_url(url, timeout=5)

    assert certificate_host.asked == ["/intermediate.crt"]


def test_hosts_sharing_an_issuer_fetch_its_certificate_once(
    root, certificate_host, https_site
):
    leaf = site_missing_its_intermediate(root, certificate_host)
    first, second = https_site(leaf), https_site(leaf)  # two servers, one issuer

    fetch.read_url(first, timeout=5)
    fetch.read_url(second, timeout=5)

    assert certificate_host.asked == ["/intermediate.crt"]


def test_without_the_fetch_the_same_server_fails(root, certificate_host, https_site):
    # The failure this fixes, shown directly with the plain context.
    url = https_site(site_missing_its_intermediate(root, certificate_host))

    with pytest.raises(urllib.error.URLError) as raised:
        fetch.connect(url, 5, None, fetch.TLS_CONTEXT)
    reason = raised.value.reason
    assert isinstance(reason, ssl.SSLCertVerificationError)
    assert reason.verify_code == fetch.MISSING_ISSUER


def refused(url: str, warnings, why: str) -> None:
    with pytest.raises(urllib.error.URLError) as raised:
        fetch.read_url(url, timeout=5, attempts=1)
    assert isinstance(raised.value.reason, ssl.SSLCertVerificationError)
    assert why in warnings.text


def test_a_self_signed_certificate_at_the_address_is_refused(
    root, certificate_host, https_site, warnings
):
    # Someone in the middle of the plain HTTP fetch could answer with a
    # self-signed CA of their own; in the trust list it would be a root.
    impostor = issue("Test Intermediate", ca=True)
    url = https_site(site_missing_its_intermediate(root, certificate_host, impostor))

    refused(url, warnings, "the certificate is self-signed")


def test_a_certificate_that_is_not_a_ca_is_refused(
    root, certificate_host, https_site, warnings
):
    not_a_ca = issue("Test Intermediate", root, ca=False)
    url = https_site(site_missing_its_intermediate(root, certificate_host, not_a_ca))

    refused(url, warnings, "the certificate is not a CA certificate")


def test_an_intermediate_from_a_root_we_do_not_trust_is_refused(
    root, certificate_host, https_site, warnings
):
    stranger = issue("Test Root", ca=True)  # same name, different key
    intermediate = issue("Test Intermediate", stranger, ca=True)
    url = https_site(
        site_missing_its_intermediate(root, certificate_host, intermediate)
    )

    refused(url, warnings, "the certificate is not signed by one of our roots")


def test_an_intermediate_that_did_not_issue_the_server_certificate_is_refused(
    root, certificate_host, https_site, warnings
):
    real = issue("Test Intermediate", root, ca=True)
    other = issue("Test Intermediate", root, ca=True)  # same name, other key
    leaf = issue(
        "localhost",
        real,
        dns="localhost",
        issuer_url=certificate_host.url("/intermediate.crt"),
    )
    certificate_host.files["/intermediate.crt"] = der(other)
    url = https_site(leaf)

    refused(url, warnings, "the certificate did not issue the server's")


def test_the_hostname_is_still_checked_after_the_intermediate_is_fetched(
    root, certificate_host, https_site
):
    intermediate = issue("Test Intermediate", root, ca=True)
    certificate_host.files["/intermediate.crt"] = der(intermediate)
    wrong_name = issue(
        "elsewhere.test",
        intermediate,
        dns="elsewhere.test",
        issuer_url=certificate_host.url("/intermediate.crt"),
    )
    url = https_site(wrong_name)

    with pytest.raises(urllib.error.URLError) as raised:
        fetch.read_url(url, timeout=5, attempts=1)
    reason = raised.value.reason
    assert isinstance(reason, ssl.SSLCertVerificationError)
    assert reason.verify_code != fetch.MISSING_ISSUER  # the hostname, now
    assert certificate_host.asked == ["/intermediate.crt"]


def test_a_server_certificate_naming_no_issuer_address_is_left_failing(
    root, certificate_host, https_site, warnings
):
    intermediate = issue("Test Intermediate", root, ca=True)
    url = https_site(issue("localhost", intermediate, dns="localhost"))

    refused(url, warnings, "sends no intermediate and names none")


def test_fetched_intermediates_go_into_a_context_that_refuses_partial_chains(root):
    intermediates = fetch.Intermediates(roots=fetch.TLS_CONTEXT)

    intermediates.add(issue("Test Intermediate", root, ca=True).certificate)

    assert intermediates.context is not None
    assert not intermediates.context.verify_flags & ssl.VERIFY_X509_PARTIAL_CHAIN
    assert intermediates.context.check_hostname
    assert intermediates.context.verify_mode == ssl.CERT_REQUIRED
