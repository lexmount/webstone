"""Native Apple Silicon releases and their CDP and screenshot interfaces."""

from dataclasses import dataclass


@dataclass(frozen=True)
class Browser:
    name: str
    version: str
    url: str
    sha256: str
    binary: str
    serve: tuple[str, ...]
    capture: tuple[str, ...]
    digest: str
    bundle: bool = False
    network_sandbox: bool = True
    upstream_flags: bool = False

    def implementation_identity(self):
        return dict(name=self.name, version=self.version, sha256=self.digest)

    def command(self, root, method, profile, flags, destination=None):
        args = self.capture if destination else self.serve
        return [
            str(root / method / self.binary),
            *(flags if self.upstream_flags else ()),
            *(s.format(profile=profile, file=destination) for s in args),
        ]


METHODS = {
    "blood-browser": Browser(
        "Blood Browser",
        "0.1.1",
        "https://registry.npmjs.org/@context-dot-dev/blood-browser-darwin-arm64/-/blood-browser-darwin-arm64-0.1.1.tgz",
        "511b539096bf98c3ee291958c32b79af77ccca27a5bbce46a232d2a9fa1fd144",
        "package/bin/blood-browser",
        ("--remote-debugging-port=19222", "about:blank"),
        ("screenshot", "--width", "800", "--height", "600", "--scale", "1", "-o", "{file}"),
        "b02733ea2353360679869e22c37fc060a695b22767d3a3339894ea3abcf9133f",
    ),
    "moli": Browser(
        "Moli",
        "1.1.37",
        "https://github.com/lexmount/moli/releases/download/v1.1.37/moli-aarch64-apple-darwin.tar.gz",
        "2bdb45d8c5f9b28296d98db99fb4ca6820a2744734ad8f005f623b9265827937",
        "moli-v1.1.37-aarch64-apple-darwin/moli",
        ("serve", "--port", "19222"),
        ("fetch", "--lazy", "--viewport", "800x600", "--dump", "screenshot"),
        "062110eb37bc0e6efd65306077c104a774269b31e414183e2939f3511fb8f357",
    ),
    "chromium": Browser(
        "Headless Chromium",
        "151.0.7922.108",
        "https://storage.googleapis.com/chrome-for-testing-public/151.0.7922.108/mac-arm64/chrome-headless-shell-mac-arm64.zip",
        "a82c956be25cc78e3ebdef10fef2d6eaf39c908d205e880a18860060e74d6c4c",
        "chrome-headless-shell-mac-arm64/chrome-headless-shell",
        (
            "--host-resolver-rules=MAP * ~NOTFOUND, EXCLUDE 127.0.0.1",
            "--remote-debugging-port=19222",
            "--user-data-dir={profile}",
            "about:blank",
        ),
        (
            "--incognito",
            "--user-data-dir={profile}",
            "--window-size=800,600",
            "--screenshot={file}",
        ),
        "2731640ebc5238cd41ace2156777441e42e9331bbaea4e05a09d4a637fe8e44e",
        bundle=True,
        network_sandbox=False,
        upstream_flags=True,
    ),
}
