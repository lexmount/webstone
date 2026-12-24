"""Recommendations select commands before calls; saved native evidence owns replay."""
import hashlib
import json
import os
import sys

import pytest

from harness.benchmarks import data
from harness.web_fetch import method_profiles
from harness.web_fetch.config import load_dataset
from harness.web_fetch.providers import build_provider
from harness.web_fetch.providers.moli import MoliWebFetchProvider
from harness.web_fetch.runner import run_evaluation
from lexbench_webfetch.models import EvalCase

PROFILE_ID = 'lexbench-web-fetch-v5.0.0-moli'


def recommendation():
    return json.loads(method_profiles.PROFILE_PATH.read_bytes())['profiles'][0]


@pytest.fixture
def synthetic_profile(tmp_path, monkeypatch):
    path = tmp_path / 'dataset.json'
    case = {'id': 'synthetic', 'name': 'Synthetic body', 'url': 'https://example.com/body',
            'category': 'static_html', 'track': 'web', 'task_kind': 'body',
            'source_benchmark': {'input_media_kind': 'html_page'},
            'expected_any': ['A complete synthetic body'], 'min_content_chars': 1}
    dataset = {'tool': 'web_fetch', 'id': 'synthetic', 'cases': [case],
               'comparison': {'kind': 'web_fetch_diagnostic', 'evidence_state': 'diagnostic'}}
    path.write_text(json.dumps(dataset), encoding="utf-8")
    profile = recommendation()
    profile['dataset_sha256'] = [hashlib.sha256(path.read_bytes()).hexdigest()]
    registry = tmp_path / 'profiles.json'
    registry.write_text(json.dumps({'schema_version': 1, 'profiles': [profile]}), encoding="utf-8")
    monkeypatch.setattr(method_profiles, 'PROFILE_PATH', registry)
    return path, dataset, profile


def provider(config=None):
    return build_provider('moli-webfetch', {'type': 'moli_webfetch',
                          'expected_reported_version': 'moli 1.1.31', **(config or {})})


def test_recommended_commands_match_the_eight_source_families():
    args = recommendation()['provider_defaults']['native_arguments_by_category']
    extras = {
        'web': '--dump html --wait-until done --timeout-ms 45000 --fail-with-body --mock --disable-css --disable-js',
        'dynamic': '--dump html --wait-until domstable --timeout-ms 45000 --fail-with-body --realtime --viewport 1920x6000 --with-frames --with-base --delay-ms 1500',
        'risk_control': '--dump html --wait-until domstable --timeout-ms 45000 --fail-with-body --realtime --viewport 1920x12000 --disable-css --with-frames --with-base --delay-ms 5000',
        'document': '--wait-until done --timeout-ms 45000 --fail-with-body',
        'web_media': '--dump html --wait-until done --timeout-ms 45000 --fail-with-body --mock --with-frames --with-base --delay-ms 1500',
        'media_file': '--timeout-ms 45000',
        'challenge': '--dump html --wait-until domcontentloaded --timeout-ms 45000 --fail-with-body --mock --disable-css --with-frames --with-base --delay-ms 5000',
        'articles': '--dump html --wait-until domcontentloaded --timeout-ms 45000 --fail-with-body --mock --disable-css --with-frames --with-base --delay-ms 1500',
    }
    assert args == {key: ['fetch', *value.split(), '--block-private-networks', '--log-level', 'info']
                    for key, value in extras.items()}
    for argv in args.values():
        assert '--http-timeout' not in argv and '--http-connect-timeout' not in argv


@pytest.mark.parametrize(('kind', 'identity'), [
    ('diting', {'expected_version': '0.18.5'}),
    ('moli_webfetch', {'expected_reported_version': 'moli 1.1.31'}),
    ('moli_webfetch', {'expected_reported_version': 'moli 1.1.35'}),
])
def test_native_profile_follows_pinned_input_in_prepared_cohort(tmp_path, kind, identity):
    binding = data.binding('webfetch')
    suite = binding['datasets'][binding['default_dataset']]
    path = 'definitions/' + suite['path'].rsplit('/', 1)[0] + '/dataset.json'
    digest = binding['files'][path]['sha256']
    prepared = {'comparison': {'input_dataset_sha256': digest}}
    config, _ = method_profiles.resolve_method_profile(kind, identity, prepared, tmp_path / 'dataset.json')
    assert config['uniform_native_parameters'] is True


def test_auto_profile_matches_input_bytes_not_a_dataset_name(synthetic_profile, tmp_path):
    path, dataset, _ = synthetic_profile
    original = provider()
    resolved = method_profiles.prepare_provider(original, dataset, path)[0]
    assert resolved.config['parameter_profile'] == PROFILE_ID
    assert method_profiles.prepare_provider(original, dataset, path)[1] == 45
    assert original.config == {'type': 'moli_webfetch', 'expected_reported_version': 'moli 1.1.31'}
    changed = tmp_path / 'different.json'
    changed.write_text(json.dumps({**dataset, 'id': 'webfetch-category-balanced'}) + ' ', encoding="utf-8")
    assert method_profiles.prepare_provider(original, dataset, changed)[0] is original
    assert method_profiles.prepare_provider(build_provider('fixture', {'type': 'fixture'}), dataset, path)[0].config == {'type': 'fixture'}


@pytest.mark.parametrize('version', [None, 'moli 1.1.15', 'moli 1.1.32', 'moli 1.1.350'])
def test_auto_profile_preserves_defaults_for_untested_versions(synthetic_profile, version):
    path, dataset, _ = synthetic_profile
    config = {'type': 'moli_webfetch'}
    if version is not None:
        config['expected_reported_version'] = version
    original = build_provider('moli-webfetch', config)
    assert method_profiles.prepare_provider(original, dataset, path) == (original, None)
    assert 'native_arguments_by_category' not in original.config


@pytest.mark.parametrize('setting', ['uniform_native_parameters', 'retain_complete_diagnostic_log'])
def test_auto_profile_preserves_explicitly_disabled_execution_settings(synthetic_profile, setting):
    path, dataset, _ = synthetic_profile
    original = provider({setting: False})
    assert method_profiles.prepare_provider(original, dataset, path) == (original, None)
    assert original.config[setting] is False
    assert 'native_arguments_by_category' not in original.config
    assert 'max_diagnostic_bytes' not in original.config


@pytest.mark.parametrize('config_name', ['providers.example.json', 'providers.resources.json'])
def test_repository_moli_configs_keep_their_original_defaults(synthetic_profile, config_name):
    from pathlib import Path

    path, dataset, _ = synthetic_profile
    config = json.loads((Path(__file__).resolve().parents[1] / 'configs' / config_name).read_text(encoding='utf-8'))
    original = build_provider('moli-webfetch', config['providers']['moli-webfetch'])
    assert original.config['expected_reported_version'] == 'moli 1.1.15'
    assert method_profiles.prepare_provider(original, dataset, path) == (original, None)


def test_explicit_profile_rejects_incompatible_version_before_execution(synthetic_profile, monkeypatch):
    path, dataset, _ = synthetic_profile
    resolved, timeout = method_profiles.prepare_provider(
        provider({'parameter_profile': PROFILE_ID, 'expected_reported_version': 'moli 1.1.15',
                  'expected_binary_sha256': '0' * 64}), dataset, path)
    assert timeout == 45
    monkeypatch.setattr(resolved, '_resolve_binary', lambda: sys.executable)
    errors = resolved.validate()
    assert errors == [f'parameter_profile {PROFILE_ID} requires expected_reported_version=moli 1.1.31 or moli 1.1.35']
    assert not hasattr(resolved, '_reported_version')


def test_frozen_source_identity_keeps_profile_through_certification(synthetic_profile, tmp_path):
    path, dataset, profile = synthetic_profile
    changed = tmp_path / 'frozen.json'
    changed.write_text('{}', encoding="utf-8")
    dataset['comparison']['input_dataset_sha256'] = profile['dataset_sha256'][0]
    resolved = method_profiles.prepare_provider(provider(), dataset, changed)[0]
    assert resolved.config['parameter_profile'] == PROFILE_ID


def test_explicit_category_replacement_keeps_other_defaults(synthetic_profile):
    path, dataset, profile = synthetic_profile
    replacement = list(profile['provider_defaults']['native_arguments_by_category']['articles'])
    replacement[replacement.index('--delay-ms') + 1] = '2500'
    config = {'binary': '/explicit/moli', 'native_arguments_by_category': {'articles': replacement}}
    resolved = method_profiles.prepare_provider(provider(config), dataset, path)[0]
    assert resolved.config['binary'] == '/explicit/moli'
    assert resolved.config['native_arguments_by_category']['articles'] == replacement
    for family in set(profile['provider_defaults']['native_arguments_by_category']) - {'articles'}:
        assert resolved.config['native_arguments_by_category'][family] == profile['provider_defaults']['native_arguments_by_category'][family]
    assert config['native_arguments_by_category'] == {'articles': replacement}
    original = provider({'parameter_profile': 'none'})
    assert method_profiles.prepare_provider(original, dataset, path)[0] is original


def test_unknown_explicit_profile_is_rejected(synthetic_profile):
    path, dataset, _ = synthetic_profile
    with pytest.raises(ValueError, match='Unknown parameter_profile'):
        method_profiles.prepare_provider(provider({'parameter_profile': 'typo'}), dataset, path)[0]


@pytest.mark.parametrize('track,kind,family', [
    ('web', 'body', 'web'), ('dynamic', 'body', 'dynamic'),
    ('risk_control', 'body', 'risk_control'), ('document', 'body', 'document'),
    ('image', 'resource', 'web_media'), ('video', 'resource', 'web_media'),
    ('image', 'file', 'media_file'), ('video', 'file', 'media_file'),
    ('challenge', 'structure', 'challenge'), ('articles', 'body', 'articles'),
])
def test_only_declared_types_select_category_arguments(synthetic_profile, track, kind, family):
    path, dataset, profile = synthetic_profile
    resolved = method_profiles.prepare_provider(provider(), dataset, path)[0]
    for url in ['https://example.com/a', 'https://unrelated.example/other?query=x']:
        case = EvalCase('case', 'Case', url, 'synthetic', [], track=track, task_kind=kind,
                        source_benchmark={'input_media_kind': 'html_page'})
        assert resolved.native_cli_command(case) == ['moli', *profile['provider_defaults']['native_arguments_by_category'][family], url]


@pytest.mark.parametrize('argv', [
    ['fetch', '--eval', 'document.body.innerText'], ['fetch', 'https://example.com'],
    ['fetch', '--timeout-ms', '45000', '--timeout-ms', '90000'],
    ['fetch', '--mock', '--realtime'], ['fetch', '--wait-until', 'unknown'],
    ['fetch', '--viewport', 'wide'], ['fetch', '--delay-ms', '-1'],
    ['fetch', '--log-level', 'secret'], ['fetch', '--dump', 'json'],
    ['fetch', '--timeout-ms', '²'], ['fetch', '--delay-ms', '４５０００'],
])
def test_case_assistance_and_invalid_options_are_rejected(argv):
    with pytest.raises(ValueError):
        MoliWebFetchProvider._validate_category_arguments(argv)


@pytest.mark.parametrize('version', ['moli 1.1.31', 'moli 1.1.35'])
def test_real_native_process_and_run_manifest_use_recommended_budget(synthetic_profile, tmp_path, version):
    path, dataset, profile = synthetic_profile
    binary = tmp_path / 'moli'
    binary.write_text('#!' + sys.executable + '\nimport sys\n'
                      f'if sys.argv[1:] == ["--version"]: print({version!r}); raise SystemExit(0)\n'
                      'assert "--timeout-ms" in sys.argv and "--http-timeout" not in sys.argv\n'
                      'print("<html><body>A complete synthetic body</body></html>")\n', encoding="utf-8")
    binary.chmod(0o700)
    configured = provider({'binary': str(binary), 'expected_reported_version': version,
                           'expected_binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest()})
    meta, cases = load_dataset(path)
    output = tmp_path / 'run'
    config_path = tmp_path / 'providers.json'
    config_path.write_text(json.dumps({'providers': {configured.name: configured.config}}), encoding="utf-8")
    records, _ = run_evaluation(output_dir=output, dataset_meta=meta, dataset_path=path,
        cases=cases, providers=[configured], provider_config_path=config_path, runs=1,
        timeout=None, delay=0, reference_policy='frozen_existing')
    manifest = json.loads((output / 'manifest.json').read_text(encoding="utf-8"))
    assert manifest['parameters']['timeout'] == 45
    assert manifest['parameters']['max_failure_retries'] == 1
    assert manifest['providers'][0]['parameter_profile'] == PROFILE_ID
    assert len(manifest['providers'][0]['parameter_profile_sha256']) == 64
    assert len(records) == 1 and records[0]['ok']
    assert records[0]['provider_metadata']['reported_version'] == version
    assert records[0]['provider_metadata']['native_readiness_timeout_ms'] == 45000
    assert records[0]['provider_metadata']['log_level'] == 'info'
    saved = json.loads((output / 'native-route-contract.json').read_text(encoding="utf-8"))
    assert PROFILE_ID in json.dumps(saved)


def test_recommended_retry_reuses_identical_native_arguments(synthetic_profile, tmp_path):
    path, _, _ = synthetic_profile
    binary = tmp_path / 'moli-retry'
    state = tmp_path / 'calls.json'
    binary.write_text('#!' + sys.executable + '\nimport json,sys\nfrom pathlib import Path\n'
        'if sys.argv[1:] == ["--version"]: print("moli 1.1.31"); raise SystemExit(0)\n'
        f'p=Path({str(state)!r})\n'
        'calls=json.loads(p.read_text(encoding="utf-8")) if p.exists() else []\n'
        'calls.append(sys.argv[1:]); p.write_text(json.dumps(calls),encoding="utf-8")\n'
        'if len(calls)==1: raise SystemExit(1)\n'
        'print("<html><body>A complete synthetic body</body></html>")\n', encoding="utf-8")
    binary.chmod(0o700)
    configured = provider({'binary': str(binary),
                           'expected_binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest()})
    meta, cases = load_dataset(path)
    records, _ = run_evaluation(output_dir=tmp_path / 'retry-run', dataset_meta=meta,
        dataset_path=path, cases=cases, providers=[configured], provider_config_path=tmp_path / 'providers.json',
        runs=1, timeout=None, delay=0, reference_policy='frozen_existing')
    calls = json.loads(state.read_text(encoding="utf-8"))
    assert len(calls) == 2 and calls[0] == calls[1]
    assert len(records) == 1 and records[0]['ok']
    retry = records[0]['provider_metadata']['retry']
    assert retry['retries_used'] == 1 and retry['physical_attempts'] == 2


@pytest.mark.parametrize('version_source', ['literal', 'dotenv'])
def test_explicit_timeout_remains_authoritative(synthetic_profile, tmp_path, monkeypatch, version_source):
    from harness.web_fetch import certification
    path, _, _ = synthetic_profile
    monkeypatch.setattr(os, 'environ', os.environ.copy())
    variable = 'WEBSTONE_TEST_MOLI_PROFILE_VERSION'
    monkeypatch.delenv(variable, raising=False)
    env_file = tmp_path / 'runtime.env'
    env_file.write_text(variable + '=moli 1.1.31\n' if version_source == 'dotenv' else '', encoding='utf-8')
    config = tmp_path / 'providers.json'
    config.write_text(json.dumps({'providers': {'moli-webfetch': {'type': 'moli_webfetch',
                                               'expected_reported_version': '${' + variable + '}'
                                               if version_source == 'dotenv' else 'moli 1.1.31'},
                                               'fixture': {'type': 'fixture'}}}), encoding="utf-8")
    commands = []
    parsed = []
    original_parse = certification.argparse.ArgumentParser.parse_args
    def remember(parser, *args, **kwargs):
        result = original_parse(parser, *args, **kwargs)
        parsed.append(result)
        return result
    monkeypatch.setattr(certification.argparse.ArgumentParser, 'parse_args', remember)
    class StopAfterFreeze(Exception):
        pass
    def stop(stage, arguments):
        commands.append(arguments)
        raise StopAfterFreeze
    monkeypatch.setattr(certification, 'run', stop)
    # Intercept before independent observation or provider execution. The
    # certifier must resolve defaults and preserve explicit caller budgets.
    for value in (None, '12'):
        output, work = tmp_path / ('out-' + str(value)), tmp_path / ('work-' + str(value))
        argv = ['--dataset', str(path), '--providers', 'fixture, moli-webfetch', '--provider-config', str(config),
                '--env-file', str(env_file),
                '--case-ids', 'synthetic', '--output', str(output), '--work-root', str(work), '--diagnostic']
        if value is not None:
            argv += ['--timeout', value]
        with pytest.raises(StopAfterFreeze):
            certification.main(argv)
        assert parsed[-1].timeout == (45 if value is None else 12)
        # The selected input is still immutable and its original identity is
        # retained for worker profile resolution after reference preparation.
        saved = json.loads((work / 'input-dataset.json').read_text(encoding="utf-8"))
        assert saved['comparison']['input_dataset_sha256'] == hashlib.sha256(path.read_bytes()).hexdigest()


def test_nonmatching_method_preserves_benchmark_default_timeout(synthetic_profile, tmp_path):
    from harness.web_fetch.benchmarks import LiveSuite
    class CustomSuite(LiveSuite):
        default_timeout = 7
    path, _, _ = synthetic_profile
    meta, cases = load_dataset(path)
    output = tmp_path / 'fixture-run'
    run_evaluation(output_dir=output, dataset_meta=meta, dataset_path=path, cases=cases,
        providers=[build_provider('fixture', {'type': 'fixture'})],
        provider_config_path=tmp_path / 'providers.json', runs=1, timeout=None,
        delay=0, reference_policy='frozen_existing', benchmark=CustomSuite())
    manifest = json.loads((output / 'manifest.json').read_text(encoding="utf-8"))
    assert manifest['parameters']['timeout'] == 7
    assert 'parameter_profile' not in manifest['providers'][0]


@pytest.mark.parametrize('order', ['provider', 'case-alternating'])
@pytest.mark.parametrize('explicit_timeout', [None, 12])
def test_benchmark_runner_shares_profile_deadline_across_methods(
        synthetic_profile, tmp_path, monkeypatch, order, explicit_timeout):
    from harness.web_fetch import benchmark_runner, network_preflight

    path, _, _ = synthetic_profile
    binary = tmp_path / 'moli'
    binary.write_text('#!' + sys.executable + '\nimport sys\n'
        'if sys.argv[1:] == ["--version"]: print("moli 1.1.31"); raise SystemExit(0)\n'
        'print("<html><body>A complete synthetic body</body></html>")\n', encoding='utf-8')
    binary.chmod(0o700)
    reference = tmp_path / 'sources' / 'synthetic'
    reference.mkdir(parents=True)
    (reference / 'reference.txt').write_text('A complete synthetic body', encoding='utf-8')
    config = tmp_path / 'providers.json'
    config.write_text(json.dumps({'providers': {
        'moli-webfetch': provider({'binary': str(binary),
            'expected_binary_sha256': hashlib.sha256(binary.read_bytes()).hexdigest()}).config,
        'fixture': {'type': 'fixture'},
    }}), encoding='utf-8')
    monkeypatch.setattr(benchmark_runner, 'load_runtime_env', lambda *args: None)
    monkeypatch.setattr(network_preflight, 'inspect_system_dns', lambda urls: {
        'schema_version': 1, 'hosts': [{'host': 'example.com', 'addresses': ['93.184.215.14'],
            'synthetic': False, 'non_public': False}],
        'usable_for_guarded_local_comparison': True,
    })
    output = tmp_path / 'mixed-run'
    argv = ['--dataset', str(path), '--provider-config', str(config),
            '--providers', 'fixture,moli-webfetch', '--workers', '1',
            '--call-order', order, '--measure-only', '--output', str(output)]
    if explicit_timeout is not None:
        argv += ['--timeout', str(explicit_timeout)]
    benchmark_runner.main(argv)
    execution = json.loads((output / 'execution.json').read_text(encoding='utf-8'))
    assert {batch['parameters']['timeout'] for batch in execution['batches']} == {explicit_timeout or 45}
    records = [json.loads(line) for line in (output / 'results.jsonl').read_text(encoding='utf-8').splitlines()]
    assert {record['provider'] for record in records} == {'fixture', 'moli-webfetch'}
    assert len(records) == 2 and all(record['ok'] for record in records)
