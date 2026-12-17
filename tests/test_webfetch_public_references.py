import pytest

from harness.reporting.publication_privacy import publication_risk


@pytest.mark.parametrize('text', [
    'HTTP Cookies: Stan\n\nrds, Privacy, and Politics',
    'PP=/home/user/fpc-3.2.2/bin/fpc',
    'Cookies: HTTP State Management Mechanism',
    '"HTTP Cookies: Standards, Privacy, and\n              Politics"',
    r'access-control-allow-credentials = %s\"true\"',
])
def test_reference_titles_are_not_headers(text):
    assert publication_risk(text.encode()) is None
    assert publication_risk((text+'\nCookie: session=example123').encode())


@pytest.mark.parametrize('text', ['Cookies: HTTP-123', 'Cookies: Standards=abc',
                                  'Cookie: example=abc', '/home/person/fpc-3.2.2/bin/fpc',
                                  '/home/user/private/key'])
def test_real_values_remain_sensitive(text):
    assert publication_risk(text.encode())
