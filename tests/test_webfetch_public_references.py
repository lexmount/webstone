import pytest

from harness.reporting.publication_privacy import publication_risk, project_file


@pytest.mark.parametrize('text', [
    'Cookies: HTTP State Management Mechanism',
    '"HTTP Cookies: Standards, Privacy, and\n              Politics"',
    r'access-control-allow-credentials = %s\"true\"',
])
def test_reference_titles_are_not_headers(text):
    assert publication_risk(text.encode()) is None
    assert publication_risk((text+'\nCookie: session=example123').encode())


@pytest.mark.parametrize('text', ['Cookies: HTTP-123', 'Cookies: Standards=abc',
                                  'Cookie: example=abc'])
def test_real_values_remain_sensitive(text):
    assert publication_risk(text.encode())


@pytest.mark.parametrize('title', [
    'Cookies: HTTP State Management Mechanism',
    'HTTP Cookies: Standards, Privacy, and Politics',
])
def test_same_line_cookie_after_reference_is_sensitive(title):
    raw = (title + '; session=example123').encode()
    assert publication_risk(raw)
    public, receipt = project_file('response.txt', raw)
    assert receipt and b'example123' not in public


@pytest.mark.parametrize('citation', [
    'Kristol, D., "HTTP Cookies: Standards, Privacy, and\n  Politics", ACM Transactions on Internet Technology',
    r'\"HTTP Cookies: Standards, Privacy, and\\nPolitics\", ACM Transactions on Internet Technology',
    'Cookies: HTTP State Management Mechanism. URL: https://httpwg.org/specs/rfc6265.html',
])
def test_inline_bibliography_preserves_only_public_citations(citation):
    raw = citation.encode()
    assert publication_risk(raw) is None
    for suffix in [b'; session=private123', b' Cookie: sid=private123', b'\nCookies: sid=private123']:
        assert publication_risk(raw + suffix)
        public, receipt = project_file('response.txt', raw + suffix)
        assert receipt and b'private123' not in public


@pytest.mark.parametrize('suffix', [
    b'; session+id=private123', b'; $sid=private123', b';\r\n sid=private123',
    b'\n\tfirst;\r\n\tsecond!id=private123', b'\r\n\tsid=private123',
])
@pytest.mark.parametrize('title', [
    b'Cookies: HTTP State Management Mechanism. URL: https://httpwg.org/specs/rfc6265.html',
    b'HTTP Cookies: Standards, Privacy, and Politics", ACM Transactions on Internet Technology',
    b'Cookies: HTTP State Management Mechanism',
])
def test_citation_does_not_hide_cookie_assignments(title, suffix):
    raw = title + suffix
    assert publication_risk(raw)
    public, receipt = project_file('response.txt', raw)
    assert receipt and b'private123' not in public
