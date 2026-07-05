from publisher import selectors


def test_every_group_has_a_primary_selector():
    for name, group in selectors.all_groups().items():
        assert group.primary, f"{name} has an empty primary selector"


def test_every_group_has_at_least_one_fallback():
    for name, group in selectors.all_groups().items():
        assert len(group.fallbacks) >= 1, f"{name} has no fallback selector"


def test_no_duplicate_selector_strings_across_groups():
    seen: dict[str, str] = {}
    for name, group in selectors.all_groups().items():
        for selector in (group.primary, *group.fallbacks):
            assert selector not in seen, (
                f"Selector {selector!r} used in both {seen.get(selector)!r} and {name!r}"
            )
            seen[selector] = name


def test_group_name_field_matches_its_registry_key():
    for key, group in selectors.all_groups().items():
        assert group.name == key
