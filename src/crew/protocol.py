"""Fixed protocol settings. Profile D is the full V4; A-C are cumulative ablations."""
PROFILES = ('A', 'B', 'C', 'D')
INITIAL_CONTEXT = 9000
EXPANDED_CONTEXT = 14000
LEGACY_CONTEXT = 22000
MAX_CALLS = 4

def settings(profile):
    if profile not in PROFILES:
        raise ValueError(f'Unknown V4 profile: {profile}')
    return {'profile': profile, 'patch_validator': 'v43-model-selected-ast-statement-with-exact-source',
            'public_contract_decomposition': profile == 'D',
            'investigator_policy': 'initial_only_then_decomposed_engineer_calls_under_four_call_cap',
            'prompt_version': 3 if profile == 'A' else 5,
            'adaptive_context': profile in ('C', 'D'),
            'targeted_rework': profile == 'D',
            'initial_context_chars': INITIAL_CONTEXT if profile in ('C','D') else LEGACY_CONTEXT,
            'expanded_context_chars': EXPANDED_CONTEXT if profile in ('C','D') else LEGACY_CONTEXT,
            'max_calls': MAX_CALLS}
