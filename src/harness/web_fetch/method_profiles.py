"""Dataset-bound method recommendations; explicit provider settings win.

Profiles are collection defaults, never task definitions or scoring rules.
The registry is data so shared run owners do not name individual methods.
"""
from __future__ import annotations

import hashlib
import json
from copy import deepcopy
from pathlib import Path

from harness.web_fetch.reference_inputs import read_dataset_bytes

PROFILE_PATH = Path(__file__).with_name('data') / 'method-profiles.json'


def _identity_errors(profile: dict, config: dict) -> list[str]:
    """Each registry field accepts one exact value or a list of alternatives."""
    errors = []
    for key, expected in profile.get('provider_identity', {}).items():
        allowed = expected if isinstance(expected, list) else [expected]
        actual = config.get(key, profile['provider_defaults'].get(key))
        if actual not in allowed:
            choices = ' or '.join(map(str, allowed))
            errors.append(f"parameter_profile {profile['id']} requires {key}={choices}")
    return errors


def profile_configuration_errors(provider_type: str, config: dict) -> list[str]:
    """Reject an explicitly selected recommendation for another binary identity."""
    selected = config.get('parameter_profile', 'auto')
    if selected in {'auto', 'none'}:
        return []
    profiles = json.loads(PROFILE_PATH.read_bytes())['profiles']
    for profile in profiles:
        if profile['id'] == selected and profile['provider_type'] == provider_type:
            return _identity_errors(profile, config)
    return ['Unknown parameter_profile for provider type: ' + str(selected)]


def prepare_provider(provider, dataset: dict, dataset_path: Path):
    """Apply data defaults without invoking an adapter's runtime operations."""
    config, timeout = resolve_method_profile(provider.type, provider.config, dataset, dataset_path)
    if config is provider.config:
        return provider, timeout
    from harness.web_fetch.providers import build_provider

    return build_provider(provider.name, config), timeout


def merge_settings(defaults: dict, overrides: dict) -> dict:
    result = deepcopy(defaults)
    for key, value in overrides.items():
        result[key] = (merge_settings(result[key], value)
                       if isinstance(result.get(key), dict) and isinstance(value, dict)
                       else deepcopy(value))
    return result


def resolve_method_profile(provider_type: str, config: dict, dataset: dict,
                           dataset_path: Path) -> tuple[dict, float | None]:
    selected = config.get('parameter_profile', 'auto')
    if selected == 'none':
        return config, None
    profiles = json.loads(PROFILE_PATH.read_bytes())['profiles']
    if selected != 'auto':
        candidates = [p for p in profiles if p['id'] == selected and p['provider_type'] == provider_type]
        if not candidates:
            raise ValueError('Unknown parameter_profile for provider type: ' + str(selected))
    else:
        candidates = [p for p in profiles if p['provider_type'] == provider_type
                      and not _identity_errors(p, config)]
        if not candidates:
            return config, None
        # A certifier retains the original source identity while freezing its
        # execution input; transformed reference/scope metadata is not a new edition.
        source = dataset.get('comparison', {}).get('input_dataset_sha256')
        digests = {source} if isinstance(source, str) else set()
        try:
            digests.add(hashlib.sha256(read_dataset_bytes(dataset_path)).hexdigest())
        except FileNotFoundError:
            if dataset_path.exists():
                raise
        candidates = [p for p in candidates if digests.intersection(p['dataset_sha256'])]
    if not candidates:
        return config, None
    if len(candidates) != 1:
        raise ValueError('Ambiguous dataset-bound method profile')
    profile = candidates[0]
    effective = merge_settings(profile['provider_defaults'], config)
    effective['parameter_profile'] = profile['id']
    effective['parameter_profile_sha256'] = hashlib.sha256(
        json.dumps(profile, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return effective, profile['timeout_seconds']
