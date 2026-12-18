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
