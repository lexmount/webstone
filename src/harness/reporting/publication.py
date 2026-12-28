"""Stage release archives from frozen inputs before installing their proof."""
from __future__ import annotations

import hashlib
import io
import json
import math
import os
import re
import shutil
import stat
import tempfile
import time
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Callable, Sequence
from contextlib import contextmanager
from dataclasses import dataclass, field
from email.utils import parsedate_to_datetime
from http.client import IncompleteRead
from pathlib import Path, PurePosixPath
from typing import NamedTuple
from urllib.error import HTTPError, URLError

from harness.artifact_auth import load_token
from harness.benchmarks.data import _TokenRedirects
from harness.record_io import file_sha256, json_bytes
from harness.safety import evidence_tree_identity, reject_evidence_symlinks
from lexbench_webfetch.paths import contained_path


@dataclass(frozen=True)
class PublicationSnapshot:
    archive: Path | None
    sha256: str | None
    sources: dict
    signatures: dict = field(default_factory=dict)

    @classmethod
    def for_inputs(cls, inputs):
        paths = dict.fromkeys(Path(path) for path in inputs)
        signatures = {path: _file_signature(path) for path in paths}
        sources = {path: _identity(path) for path in paths}
        if any(_file_signature(path) != signatures[path] for path in paths):
            raise ValueError('publication inputs changed during snapshot creation')
        return cls(None, None, sources, signatures)

    def check(self) -> None:
        for path, value in {
            **self.sources, **({self.archive: self.sha256} if self.archive else {})
        }.items():
            signature = _file_signature(path)
            # Windows ctime is creation time, so retain byte checks there.
            if os.name != 'nt' and self.signatures.get(path) == signature:
                continue
            if _identity(path) != value or _file_signature(path) != signature:
                raise ValueError('publication inputs changed after validation')
            self.signatures[path] = signature

    def verify(self) -> None:
        """Rehash the complete bytes at the final publication boundary."""
        for path, value in {
            **self.sources, **({self.archive: self.sha256} if self.archive else {})
        }.items():
            if _identity(path) != value:
                raise ValueError('publication inputs changed after validation')


def _file_signature(path: Path):
    """Kernel change times prevent same-size writes or restored mtimes hiding edits."""
    entries = {}

    def visit(current, relative: str, info):
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('Publication inputs contain a symlink')
        entries[relative] = (info.st_dev, info.st_ino, info.st_mode,
                             info.st_size, info.st_mtime_ns, info.st_ctime_ns)
        if stat.S_ISDIR(info.st_mode):
            with os.scandir(current) as children:
                for child in children:
                    visit(child.path, relative + '/' + child.name, child.stat(follow_symlinks=False))
        elif not stat.S_ISREG(info.st_mode):
            raise ValueError('Publication inputs must be regular files or directories')

    visit(path, '', path.lstat())
    return entries


@contextmanager
def snapshot_publication(archive: Path, *, inputs: Sequence[Path]):
    """Upload a private byte-exact copy while guarding the release authority."""
    authority = PublicationSnapshot.for_inputs((archive, *inputs))
    with tempfile.TemporaryDirectory(prefix='publication-snapshot-') as work:
        frozen = Path(work) / 'archive.zip'
        shutil.copyfile(archive, frozen)
        snapshot = PublicationSnapshot(
            frozen, authority.sources[archive], authority.sources, authority.signatures
        )
        snapshot.check()
        yield snapshot


def archive_inventory(source: Path | bytes) -> dict[str, str]:
    """Compare exported ZIPs without accepting duplicate paths or extracting files."""
    with zipfile.ZipFile(io.BytesIO(source) if isinstance(source, bytes) else source) as archive:
        members = [item for item in archive.infolist() if not item.is_dir()]
        names = [item.filename for item in members]
        if not names or len(names) != len(set(names)):
            raise ValueError('publication ZIP requires nonempty unique file paths')
        return {item.filename: hashlib.sha256(archive.read(item)).hexdigest() for item in members}


def _identity(path: Path):
    reject_evidence_symlinks(path)
    if path.is_dir():
        return evidence_tree_identity(path)
    if not path.is_file():
        raise ValueError(f'missing publication input: {path}')
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _destination(path: Path) -> None:
    if path.is_symlink():
        raise ValueError('publication destination must not be a symlink')
    if path.exists() and not path.is_file():
        raise ValueError('publication destination must be a regular file')


def package_archive(
    report: Path,
    output: Path,
    receipt: Path,
    *,
    inputs: Sequence[Path],
    validate: Callable[[], None],
    attest: Callable[[Path], dict],
    excluded: Sequence[str] = (),
    max_files: int | None = None,
    max_bytes: int | None = None,
) -> dict:
    """Failed gates, drift or installation retain the preceding local release.

    Archive and proof are individually renamed atomically. Their existing hash
    binding makes an interrupted two-file installation fail publisher validation.
    Handled installation errors restore both preceding files.
    """
    declared = {path: path.parent.resolve() for path in (output, receipt)}
    for path in declared:
        _destination(path)
        if any(path.resolve().is_relative_to(source.resolve()) for source in (report, *inputs)
               if source.is_dir()):
            raise ValueError('publication outputs must stay outside their inputs')
        if any(path.resolve() == source.resolve() for source in inputs):
            raise ValueError('publication output cannot replace an input')
    if output.resolve() == receipt.resolve():
        raise ValueError('archive and attestation must have distinct destinations')
    output = output.parent.resolve() / output.name
    receipt = receipt.parent.resolve() / receipt.name
    before = {path: _identity(path) for path in dict.fromkeys((report, *inputs))}
    complete = before[report]
    if not isinstance(complete, dict):
        raise ValueError('publication source must be a directory')
    inventory = {name: digest for name, digest in complete.items() if name not in excluded}
    if (not inventory
            or (max_files is not None and len(inventory) > max_files)):
        raise ValueError(f'publication file count is outside the permitted range: {max_files}')
    for name in inventory:
        contained_path(report, name, reject_symlinks=True)
        parts = Path(name).parts
        if any(part.startswith('.') or part in {'node_modules', '__MACOSX'} for part in parts):
            raise ValueError(f'unsafe publication path: {name}')
    destinations = {path: _identity(path) if path.exists() else None for path in (output, receipt)}

    def unchanged():
        if any(path.parent.resolve() != parent for path, parent in declared.items()):
            raise ValueError('publication destination parent changed during packaging')
        if any(_identity(path) != value for path, value in before.items()):
            raise ValueError('publication inputs changed during packaging')
        for path, value in destinations.items():
            _destination(path)
            if (_identity(path) if path.exists() else None) != value:
                raise ValueError('publication destination changed during packaging')

    validate()
    unchanged()
    output.parent.mkdir(parents=True, exist_ok=True)
    receipt.parent.mkdir(parents=True, exist_ok=True)
    # Separate staging directories keep each final rename on its own filesystem.
    with tempfile.TemporaryDirectory(prefix='.release-', dir=output.parent) as archive_work, \
            tempfile.TemporaryDirectory(prefix='.proof-', dir=receipt.parent) as proof_work:
        staged = Path(archive_work) / 'archive.zip'
        proof = Path(proof_work) / 'attestation.json'
        with zipfile.ZipFile(staged, 'w', zipfile.ZIP_DEFLATED) as archive:
            for name in sorted(inventory):
                archive.write(report / name, name)
        if max_bytes is not None and staged.stat().st_size > max_bytes:
            raise ValueError('publication package exceeds staged-upload limit')
        result = attest(staged)
        proof.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        unchanged()
        # Verify the archive itself, independently of a later source-tree hash.
        with zipfile.ZipFile(staged) as archive:
            if {name: hashlib.sha256(archive.read(name)).hexdigest()
                    for name in archive.namelist()} != inventory:
                raise ValueError('archive differs from validated report bytes')
        backups = {}
        for path, work in ((output, archive_work), (receipt, proof_work)):
            if path.exists():
                backup = Path(work) / 'previous'
                shutil.copyfile(path, backup)
                backups[path] = backup
        unchanged()
        installed = []
        try:
            for source, target in ((staged, output), (proof, receipt)):
                source.replace(target)
                installed.append(target)
        except BaseException:
            for target in reversed(installed):
                if target in backups:
                    try:
                        backups[target].replace(target)
                    except OSError as error:
                        descriptor, recovery = tempfile.mkstemp(
                            prefix='.' + target.name + '-recovery-', dir=target.parent
                        )
                        os.close(descriptor)
                        shutil.copyfile(backups[target], recovery)
                        raise RuntimeError(
                            f'publication rollback failed; original retained at {recovery}'
                        ) from error
                else:
                    target.unlink(missing_ok=True)
            raise
    return result


def public_share_context(base: str, share_url: str) -> tuple[str, str]:
    """Resolve a legacy share or main work link within the selected service mount."""
    target, authority = urllib.parse.urlsplit(share_url), urllib.parse.urlsplit(base)
    mount = authority.path.rstrip("/")
    if (target.scheme != authority.scheme or target.netloc != authority.netloc
            or not target.path.startswith(mount + "/") or target.query or target.fragment):
        raise ValueError("publication has no valid same-origin public share URL")
    relative = target.path[len(mount):]
    match = re.fullmatch(r"/(v|s)/([A-Za-z0-9_-]+)", relative)
    if match is None:
        raise ValueError("publication has no valid public share token")
    return relative, match[2] if match[1] == "v" else ""


def export_manifest_files(manifest: dict, version: str) -> list[dict]:
    """Validate the immutable file inventory returned by a manifest export."""
    if (not isinstance(manifest, dict) or manifest.get("assembled") is not False
            or manifest.get("versionId") != version):
        raise ValueError("Export manifest differs from its version baseline")
    files = manifest.get("files")
    if not isinstance(files, list) or not files:
        raise ValueError("Export manifest omitted original files")
    names = set()
    for entry in files:
        if not isinstance(entry, dict):
            raise ValueError("Invalid original file in export manifest")
        name, size = entry.get("path"), entry.get("size")
        if (not isinstance(name, str) or not name or "\\" in name
                or PurePosixPath(name).is_absolute() or ".." in PurePosixPath(name).parts
                or str(PurePosixPath(name)) != name or name in names
                or type(size) is not int or size < 0):
            raise ValueError("Invalid original file in export manifest")
        names.add(name)
    return files


def export_original_url(descriptor: dict, version: str, path: str) -> str:
    """Bind a signed original download to its version and submitted filename."""
    address = urllib.parse.urlsplit(str(descriptor.get("url") or ""))
    if (descriptor.get("assembled") is not False or descriptor.get("versionId") != version
            or descriptor.get("filename") not in {path, PurePosixPath(path).name}
            or address.scheme != "https" or not address.hostname
            or address.username or address.password or address.fragment):
        raise ValueError("Original download descriptor differs from its file binding")
    return descriptor["url"]


def _rate_limit_delay(error):
    header = error.headers.get('Retry-After', '') if error.headers else ''
    delay = 30.0
    if header:
        try:
            delay = float(header)
        except ValueError:
            try:
                delay = parsedate_to_datetime(header).timestamp() - time.time()
            except (TypeError, ValueError, OverflowError):
                pass
    if not math.isfinite(delay) or delay > 120:
        raise error
    return max(1.0, delay)

def read_public_response(address, consume):
    """Retry an anonymous read, recreating all consumer state on each attempt."""
    for attempt in range(3):
        try:
            with urllib.request.urlopen(address, timeout=180) as response:
                return consume(response)
        except HTTPError as error:
            if error.code != 429 and not 500 <= error.code < 600 or attempt == 2:
                raise
            delay = _rate_limit_delay(error) if error.code == 429 else 2**attempt
            error.close()
        except (URLError, TimeoutError, IncompleteRead, ConnectionError):
            if attempt == 2:
                raise
            delay = 2**attempt
        time.sleep(delay)
    raise RuntimeError("Public read exhausted retries")


def public_delivery_manifest(served: bytes, *, base: str, version: str, path: str) -> dict | None:
    """Read one immutable delivery inventory using the host loader pagination contract."""
    match = re.search(
        rb'<script id="artifact-delivery-config" type="application/json">(.*?)</script>',
        served, re.S,
    )
    if not match:
        return None
    config = json.loads(match[1])
    root = config.get("root", "")
    prefix = base.rstrip("/") + "/api/delivery/"
    if (not isinstance(root, str) or not root.startswith(prefix + "d1.")
            or not re.fullmatch(r"[A-Za-z0-9._-]+/", root[len(prefix):])
            or config.get("file") != path
            or config.get("manifestUrl") != root.rstrip("/") + "?__manifest=1"):
        raise ValueError("Invalid delivery configuration")
    manifest_url = config["manifestUrl"]
    cursor = -1
    files = []
    for _ in range(21):
        manifest = read_public_response(manifest_url, json.load)
        if manifest.get("versionId") != version:
            raise ValueError("Delivery version differs")
        files.extend(manifest.get("files") or [])
        if len(files) > 2000:
            raise ValueError("Too many delivery files")
        next_cursor = manifest.get("nextCursor")
        if next_cursor is None:
            export_manifest_files({"assembled": False, "versionId": version,
                                   "files": [{"path": item.get("path"), "size": item.get("size", 0)}
                                             for item in files]}, version)
            return {**manifest, "files": files}
        if type(next_cursor) is not int or next_cursor <= cursor:
            raise ValueError("Invalid delivery file cursor")
        cursor = next_cursor
        manifest_url = config["manifestUrl"] + "&" + urllib.parse.urlencode(
            {"cursor": cursor, "file": path}
        )
    raise ValueError("Too many delivery inventory pages")


def public_original_html(served: bytes, *, base: str, version: str, path: str) -> bytes | None:
    """Resolve a delivery entry without forwarding publication credentials."""
    manifest = public_delivery_manifest(served, base=base, version=version, path=path)
    if manifest is None:
        return None
    files = [item for item in manifest["files"] if item.get("path") == path]
    if len(files) != 1:
        raise ValueError("Delivery omitted requested HTML")
    url = export_original_url({"assembled": False, "versionId": version,
                               "filename": path, "url": files[0]["url"]}, version, path)
    return read_public_response(url, lambda response: response.read())

def atomic_write(path: Path, payload: bytes) -> None:
    _destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, name = tempfile.mkstemp(prefix='.' + path.name + '.', dir=path.parent)
    temporary = Path(name)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
        _destination(path)
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)


class PublicationResponse(NamedTuple):
    status: int
    body: bytes
    headers: dict[str, str]


@dataclass(frozen=True)
class PublicationClient:
    """One publisher's Artifact Site request behaviour, selected by data rather than a copied client."""

    user_agent: str | None
    timeout: int = 240
    put_timeout: int | None = None
    return_http_errors: bool = False
    authorization_first: bool = True

    def timeout_for(self, method: str | None) -> int:
        return self.put_timeout if method == 'PUT' and self.put_timeout is not None else self.timeout

    def headers(
        self, base: str, content_type: str | None = None, *,
        authenticated: bool = True, extra_headers: dict[str, str] | None = None,
    ) -> dict[str, str]:
        identity = {'User-Agent': self.user_agent} if self.user_agent else {}
        credential = {'Authorization': 'Bearer ' + load_token(base_url=base)} if authenticated else {}
        headers = {**credential, **identity} if self.authorization_first else {**identity, **credential}
        if content_type:
            headers['Content-Type'] = content_type
        headers.update(extra_headers or {})
        return headers

    def request(
        self, base: str, path: str, data: bytes | None = None, content_type: str | None = None, *,
        method: str | None = None, authenticated: bool = True,
        extra_headers: dict[str, str] | None = None,
    ) -> PublicationResponse:
        headers = self.headers(base, content_type, authenticated=authenticated, extra_headers=extra_headers)
        request = urllib.request.Request(base + path, data=data, headers=headers, method=method)
        try:
            opener = urllib.request.build_opener(_TokenRedirects())
            with opener.open(request, timeout=self.timeout_for(method)) as response:
                return PublicationResponse(response.status, response.read(), dict(response.headers.items()))
        except HTTPError as error:
            if not self.return_http_errors:
                raise
            try:
                return PublicationResponse(error.code, error.read(), dict(error.headers.items()))
            finally:
                error.close()


def response_json(status: int, raw: bytes, *, operation: str) -> dict:
    """Decode an Artifact Site response without hiding its HTTP failure."""
    if not 200 <= status < 300:
        detail = raw.decode('utf-8', errors='replace').strip()[:500] or 'empty response'
        raise RuntimeError(f'{operation} failed with HTTP {status}: {detail}')
    try:
        value = json.loads(raw)
    except (TypeError, ValueError) as error:
        raise RuntimeError(f'{operation} returned HTTP {status} without a valid JSON response') from error
    if not isinstance(value, dict):
        raise RuntimeError(f'{operation} returned a non-object JSON response')
    return value


def multipart_archive(
    archive: Path, title: str, *, boundary_prefix: str, filename: str, boundary_seed: bytes | None = None,
    private_until_filed: bool = False,
) -> tuple[bytes, str]:
    """Build the same body for the same release so a retried operation replays identical bytes."""
    seed = boundary_seed if boundary_seed is not None else title.encode() + b'\0' + file_sha256(archive).encode()
    boundary = boundary_prefix + hashlib.sha256(seed).hexdigest()[:32]
    parts = [('mode', 'zip'), ('title', title)]
    if private_until_filed:
        parts.append(('privateUntilFiled', 'true'))
    fields = [
        f'--{boundary}\r\nContent-Disposition: form-data; name="{key}"\r\n\r\n{value}\r\n'.encode()
        for key, value in parts
    ]
    fields.append(
        f'--{boundary}\r\nContent-Disposition: form-data; name="file"; '
        f'filename="{filename}"\r\nContent-Type: application/zip\r\n\r\n'.encode()
        + archive.read_bytes()
        + b'\r\n'
    )
    fields.append(f'--{boundary}--\r\n'.encode())
    return b''.join(fields), 'multipart/form-data; boundary=' + boundary


def _without_secrets(value):
    if isinstance(value, dict):
        return {key: _without_secrets(item) for key, item in value.items()
                if key not in {'editToken', 'claimToken', 'token'}}
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    return value


def write_receipt(path: Path, value: dict) -> bytes:
    """Persist a private receipt without any credential the service returned; return its bytes."""
    payload = json_bytes(_without_secrets(value))
    atomic_write(path, payload)
    os.chmod(path, 0o600)
    return payload


def recover_binding(
    profile: Path, attestation: Path, journal: Path, *, schema: str,
    legacy_schema: str | None = None, writer: Callable = atomic_write,
) -> None:
    for path in (profile, attestation, journal):
        _destination(path)
    if not journal.exists():
        return
    if len({path.resolve() for path in (profile, attestation, journal)}) != 3:
        raise ValueError('publication binding paths must be distinct')
    pending_bytes = journal.read_bytes()
    pending = json.loads(pending_bytes)
    if not isinstance(pending, dict):
        raise ValueError('invalid pending publication binding')
    target_profile = pending.get('profile')
    target_proof = pending.get('attestation')
    if not isinstance(target_profile, dict) or not isinstance(target_proof, dict):
        raise ValueError('invalid pending publication binding payload')
    payloads = {'profile': json_bytes(target_profile), 'attestation': json_bytes(target_proof)}
    desired = {key: hashlib.sha256(data).hexdigest() for key, data in payloads.items()}
    if target_proof.get('profile_sha256') != desired['profile']:
        raise ValueError('pending publication binding has an invalid profile hash')
    targets = {'profile': profile.resolve(), 'attestation': attestation.resolve()}
    if pending.get('schema') == schema:
        if pending.get('targets') != {key: str(path) for key, path in targets.items()}:
            raise ValueError('pending publication binding targets differ from this authority')
        previous = pending.get('previous')
        if not isinstance(previous, dict) or set(previous) != set(targets) or any(
            not isinstance(value, str) or not re.fullmatch('[0-9a-f]{64}', value)
            for value in previous.values()
        ):
            raise ValueError('pending publication binding has invalid source hashes')
    elif legacy_schema is not None and pending.get('schema') == legacy_schema:
        # Old journals lacked before-hashes. They can safely finish proof installation
        # only once the intended profile is already present; never replace another profile.
        current = json.loads(attestation.read_bytes())
        if (_identity(profile) != desired['profile'] or not isinstance(current, dict)
                or {k: v for k, v in current.items() if k != 'profile_sha256'}
                != {k: v for k, v in target_proof.items() if k != 'profile_sha256'}):
            raise ValueError('legacy publication binding differs from current authority')
        previous = {key: _identity(path) for key, path in targets.items()}
    else:
        raise ValueError('invalid pending publication binding schema')

    def unchanged():
        _destination(journal)
        if journal.read_bytes() != pending_bytes:
            raise ValueError('pending publication binding changed during recovery')
        if targets != {'profile': profile.resolve(), 'attestation': attestation.resolve()}:
            raise ValueError('publication binding target changed during recovery')
        for key, path in targets.items():
            _destination(path)
            if _identity(path) not in (previous[key], desired[key]):
                raise ValueError('publication authority changed during binding recovery')

    unchanged()
    for key, path in targets.items():
        unchanged()
        if _identity(path) != desired[key]:
            writer(path, payloads[key])
    unchanged()
    if any(_identity(path) != desired[key] for key, path in targets.items()):
        raise ValueError('publication binding did not install the complete authority')
    journal.unlink()


def bind_publication_files(
    profile: Path, attestation: Path, journal: Path, *, publication: dict, schema: str,
    expected: dict | None = None, writer: Callable = atomic_write,
) -> None:
    for path in (profile, attestation, journal):
        _destination(path)
    if len({path.resolve() for path in (profile, attestation, journal)}) != 3:
        raise ValueError('publication binding paths must be distinct')
    if journal.exists():
        raise ValueError('recover the pending publication binding before a new binding')
    before = {path: _identity(path) for path in (profile, attestation)}
    if expected is not None and any(before[path] != expected.get(path) for path in before):
        raise ValueError('publication authority changed before binding')
    updated = json.loads(profile.read_bytes())
    proof = json.loads(attestation.read_bytes())
    if not isinstance(updated, dict) or not isinstance(proof, dict):
        raise ValueError('publication authority must contain JSON objects')
    if not isinstance(updated.get('publication', {}), dict):
        raise ValueError('invalid publication target')
    updated.setdefault('publication', {}).update(publication)
    proof['profile_sha256'] = hashlib.sha256(json_bytes(updated)).hexdigest()
    pending = {
        'schema': schema,
        'targets': {'profile': str(profile.resolve()), 'attestation': str(attestation.resolve())},
        'previous': {'profile': before[profile], 'attestation': before[attestation]},
        'profile': updated, 'attestation': proof,
    }
    if any(_identity(path) != digest for path, digest in before.items()):
        raise ValueError('publication authority changed while preparing binding')
    atomic_create(journal, json_bytes(pending))
    recover_binding(profile, attestation, journal, schema=schema, writer=writer)


def atomic_create(path: Path, payload: bytes) -> None:
    """Install a complete new journal without replacing another process's record."""
    _destination(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='.' + path.name + '.', dir=path.parent) as work:
        staged = Path(work) / 'record'
        atomic_write(staged, payload)
        os.link(staged, path)


@dataclass(frozen=True)
class PublicationOperation:
    journal: Path
    prefix: str
    writer: Callable = atomic_create

    def pending(self, identity: dict, *, allow_create: bool) -> tuple[dict, bool]:
        _destination(self.journal)
        if self.journal.exists():
            pending = json.loads(self.journal.read_bytes())
            if not isinstance(pending, dict):
                raise ValueError('invalid pending Artifact Site operation')
            key = pending.pop('key', None)
            if (pending != identity or not isinstance(key, str)
                    or not re.fullmatch(r'[A-Za-z0-9._:-]{8,128}', key)):
                raise ValueError('pending Artifact Site operation differs from this release')
            return {**pending, 'key': key}, True
        if not allow_create:
            raise ValueError('no bound site or matching pending creation operation')
        pending = {**identity, 'key': self.prefix + uuid.uuid4().hex}
        try:
            self.writer(self.journal, json_bytes(pending))
        except FileExistsError:
            return self.pending(identity, allow_create=False)
        return pending, False

    def completed(self, key: str, *, request: Callable, decode: Callable):
        try:
            status, raw = request('/api/operations/' + urllib.parse.quote(key))
        except HTTPError as error:
            if error.code != 404:
                raise
            error.close()
            return None
        if status == 404:
            return None
        operation = decode(status, raw, operation='operation recovery')
        state = operation.get('status')
        if state == 'running':
            raise RuntimeError('Artifact Site operation is still running; retry this command later')
        if state == 'retryable':
            return None
        if state != 'completed':
            raise RuntimeError('Artifact Site operation returned an unknown recovery status')
        result, http_status = operation.get('result'), operation.get('httpStatus')
        if not isinstance(result, dict) or type(http_status) is not int:
            raise RuntimeError('completed Artifact Site operation omitted its result')
        return http_status, json.dumps(result, ensure_ascii=False).encode()

    def upload(
        self, path: str, payload: bytes, content_type: str, identity: dict, *,
        allow_create: bool, request: Callable, decode: Callable, guard: Callable = lambda: None,
    ) -> tuple[int, bytes]:
        guard()
        pending, resumed = self.pending(identity, allow_create=allow_create)
        if resumed:
            recovered = self.completed(pending['key'], request=request, decode=decode)
            if recovered is not None:
                return recovered
        guard()
        return request(path, payload, content_type,
                       extra_headers={'Idempotency-Key': pending['key']})

    def clear(self, identity: dict) -> None:
        _destination(self.journal)
        if self.journal.exists():
            self.pending(identity, allow_create=False)
            self.journal.unlink()


def binding_receipt_matches(
    path: Path, *, base: str, archive_sha256: str, slug: str, version: str,
    version_field: str = 'version',
) -> bool:
    _destination(path)
    if not path.exists():
        return False
    receipt = json.loads(path.read_bytes())
    return (isinstance(receipt, dict) and receipt.get('phase') == 'binding'
            and receipt.get('verified') is False and receipt.get('base_url') == base
            and receipt.get('archive_sha256') == archive_sha256 and receipt.get('slug') == slug
            and receipt.get(version_field) == version)
