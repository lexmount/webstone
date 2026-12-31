import pytest


@pytest.mark.parametrize(('text', 'expected'), [
    ('Latitude -13.9865846103', True), ('Latitude -13.99', True),
    ('Latitude 13°59′30″S', True), ('Latitude 13°59\'30"S', True), ('Latitude 13°59′60″S', False), ('Latitude 13°59′30″N', False), ('Latitude 13°59′S', True), ('Latitude 13°59′N', False),
    ('Latitude 13°61′S', False), ('Latitude 19°30′S', False),
])
def test_numeric_coordinate_evidence_preserves_hemisphere_and_minute_bounds(text, expected):
    from lexbench_websearch.answer_rules import match_reference_answer

    reference = '-13.99 (acceptable range: anything between -14.01 and -13.95)'
    assert match_reference_answer(reference, text) is expected

from lexbench_websearch.answer_rules import match_reference_answer, reference_rule


def test_explicit_alternative_without_annotation():
    ref = "tramp steamer (or collier)"
    assert match_reference_answer(ref, "The vessel resembled a collier.")
    assert match_reference_answer(ref, "It resembled a tramp steamer.")
    assert not match_reference_answer(ref, "The steamship had a collision.")


def test_numeric_range_checks_entire_number_and_bounds():
    ref = "150 (acceptable range: anything between 148 and 152)"
    for text in ("148 engravings", "150 engravings", "152 engravings"):
        assert match_reference_answer(ref, text)
    for text in (
        "147 engravings",
        "153 engravings",
        "1,150 engravings",
        "150.9.5",
        "1150",
        "-150",
        "150%",
    ):
        assert not match_reference_answer(ref, text)


def test_units_and_percent_are_not_discarded():
    ref = "55% (acceptable range: anything between 54% and 56%)"
    assert match_reference_answer(ref, "It was 55%.")
    assert not match_reference_answer(ref, "There were 55 people.")
    length = "390 metres (acceptable range: anything between 386 and 394 metres)"
    assert match_reference_answer(length, "The bridge spans 390 metres long")
    assert not match_reference_answer(length, "It is 390 feet long")


def test_grouped_decimal_values_and_scale():
    ref = "1.65 million USD (acceptable range: anything between 1.6 million and 1.7 million USD)"
    assert match_reference_answer(ref, "It cost 1.65 million USD in total")
    assert not match_reference_answer(ref, "It cost 1.65 USD in total")
    assert not match_reference_answer(ref, "It cost 1.75 million USD in total")
    ref = "10,990,502 (acceptable range: anything between 10,440,976 and 11,540,028)"
    assert match_reference_answer(ref, "Population: 11,000,000 people")
    assert not match_reference_answer(ref, "Population: 12,000,000 people")


def test_dimensions_and_fixed_duration_prefix():
    ref = "405 x 480 cm (acceptable range: [400-409] x [475-485] cm)"
    assert match_reference_answer(ref, "The work measures 405 × 480 cm.")
    assert not match_reference_answer(ref, "The work measures 480 × 405 cm.")
    assert not match_reference_answer(ref, "The work measures 405 × 480 inches.")
    ref = (
        "1 year, 161 days (acceptable range: 1 year, anything between 160 and 162 days)"
    )
    assert match_reference_answer(ref, "It lasted 1 year, 160 days in total.")
    assert not match_reference_answer(ref, "It lasted 2 years, 160 days in total.")
    assert not match_reference_answer(ref, "It lasted 160 days in total.")


def test_inline_alternative_preserves_rest_of_answer():
    ref = "A, B, C♯, D, E, F (or E♯), F♯, G♯"
    assert match_reference_answer(ref, "A, B, C♯, D, E, E♯, F♯, G♯")
    assert not match_reference_answer(ref, "E♯")
    assert not match_reference_answer(ref, "A, B, C, D, E, F, F, G")


def test_quoted_alias_and_unknown_parenthetical():
    ref = 'Second Empire (also know as "French Empire" or "2nd Empire/Italianate")'
    assert match_reference_answer(ref, "It has a French Empire design.")
    assert not match_reference_answer(ref, "It is a French design.")
    ref = "There's a hero (if you look inside your heart)"
    assert reference_rule(ref)["unsupported_annotation"]
    assert not match_reference_answer(ref, "There's a hero")
    assert match_reference_answer(ref, ref)


def test_unknown_range_is_explicit_and_base_retained():
    ref = "150 (acceptable range: roughly nearby)"
    assert reference_rule(ref)["unsupported_annotation"] == "roughly nearby"
    assert match_reference_answer(ref, "150 objects")
    assert not match_reference_answer(ref, "149 objects")


def test_literal_numeric_formatting_preserves_numeric_identity():
    assert match_reference_answer("120,000 euros", "Damages of 120000 euros.")
    assert not match_reference_answer("120,000 euros", "Damages of 120 euros.")
    assert not match_reference_answer("150", "1150")
    assert not match_reference_answer("1.5", "15")


def test_quantity_modifiers_remain_part_of_literal_and_ranged_units():
    for ref in ("390 m", "390 m (acceptable range: anything between 386 and 394 m)"):
        assert match_reference_answer(ref, "The bridge is 390 m long.")
        for invalid in (
            "390 m/s",
            "390 m / s",
            "390 m per second",
            "390 m²",
            "390 m^2",
            "390 m2",
        ):
            assert not match_reference_answer(ref, invalid), (ref, invalid)
    for ref in ("150", "150 (acceptable range: anything between 148 and 152)"):
        assert match_reference_answer(ref, "150 people")
        for invalid in ("150%", "150 %", "150‰", "150 per second", "150/second"):
            assert not match_reference_answer(ref, invalid), (ref, invalid)
    assert match_reference_answer("150%", "It rose 150 %.")
    assert not match_reference_answer("150%", "It rose 150 people.")


def test_squared_reference_retains_its_explicit_power():
    ref = "74,500 km2 (acceptable range: anything between 70,775 and 78,225 km2)"
    assert match_reference_answer(ref, "The area is 74500 km².")
    assert not match_reference_answer(ref, "The distance is 74500 km.")
    assert not match_reference_answer(ref, "The rate is 74500 km²/s.")


@pytest.mark.parametrize(
    "regression_id",
    [
        "numeric-literal-start-boundaries",
        "numeric-literal-inner-boundaries",
        "numeric-range-fixed-prefix-boundaries",
        "grouped-dimension-quantities",
        "quantity-internal-operators",
        "quantity-leading-operators",
        "quantity-leading-groups",
        "quantity-trailing-groups",
        "quantity-unicode-operators",
        "quantity-answer-formatting",
        "quantity-internal-identifiers",
    ],
)
def test_numeric_quantities_through_public_scoring(regression_id):
    from lexbench_websearch.qualification import validate_regressions

    validate_regressions(
        {
            "root_cause": "Numeric quantity rules must preserve complete values and explicit compounds",
            "regression_ids": [regression_id],
        }
    )


@pytest.mark.parametrize(
    "text, expected",
    [
        ("The court awarded **120,000 euros**.", True),
        ("Answer:\n- 120,000 euros", True),
        ("+ 120,000 euros", True),
        ("The court awarded + 120,000 euros.", True),
        ("**-120,000 euros**", False),
        ("**120,000 euros**/s", False),
    ],
)
def test_formatted_answers_on_frozen_factual_task(text, expected):
    from lexbench_websearch.inputs import load_dataset
    from lexbench_websearch.scoring import evaluate, task_acceptance

    original = next(
        c for c in load_dataset("factual-v1")["cases"] if c["id"] == "sqv-5"
    )
    case = dict(original, answer_match_rule="published-answers/2")
    results = [{"url": "https://docs.test/fact", "snippet": text}]
    metrics = evaluate(case, results)
    assert bool(metrics["answer_in_preview_5"]) == expected
    assert (
        task_acceptance(case, {"results": results, "metrics": metrics}, cutoff=5)
        == expected
    )
    assert results[0]["snippet"] == text
@pytest.mark.parametrize(('text', 'expected'), [
    ('It rained 6.9 mil\u00adlime\u00adtres.', True),
    ('It rained 69 mil\u00adlime\u00adtres.', False),
    ('It rained -6.9 mil\u00adlime\u00adtres.', False),
    ('It rained 6.9 milli-metres.', False),
])
def test_discretionary_hyphens_do_not_change_quantities_or_remove_visible_signs(text, expected):
    from lexbench_websearch.answer_rules import match_reference_answer

    answer = '6.9 millimetres (acceptable range: anything between 6.83 and 6.97 millimetres)'
    assert match_reference_answer(answer, text) is expected


@pytest.mark.parametrize(
    "reference,text,expected",
    [
        ("Northbridge 2 - 1 Southbank", "HT Northbridge 2-1 Southbank", True),
        ("Northbridge 2-1 Southbank", "FT Northbridge 2 - 1 Southbank", True),
        ("Northbridge 2 - 1 Southbank", "Northbridge 2-2 Southbank", False),
        ("Northbridge 2 - 1 Southbank", "Northbridge 2-1.5 Southbank", False),
        ("Northbridge 2 - 1 Southbank", "Northbridge 2-1% Southbank", False),
        ("-150", "The temperature was - 150 degrees.", True),
        ("150", "The temperature was - 150 degrees.", False),
        ("-150", "The interval was 100-150.", False),
        ("1 150", "The expression was 1-150.", False),
        ("1 150", "The expression was 1+150.", False),
        ("1 + 150", "The expression was 1+150.", True),
    ],
)
def test_signed_compound_spacing_preserves_values_through_public_scoring(
    reference, text, expected
):
    from lexbench_websearch.scoring import evaluate, task_acceptance

    case = {
        "reference_answer": reference,
        "answer_match_rule": "published-answers/2",
    }
    results = [{"url": "https://records.test/result", "snippet": text}]
    metrics = evaluate(case, results)
    assert bool(metrics["answer_in_preview_5"]) is expected
    assert task_acceptance(case, {"results": results, "metrics": metrics}, cutoff=5) is expected


def test_signed_compound_revision_has_paired_production_controls():
    from harness.web_search.revisions import validate_revision_controls

    validate_revision_controls({
        "root_cause": "Sign spacing must preserve an explicitly declared numeric compound.",
        "regression_ids": ["signed-compound-spacing"],
    })


@pytest.mark.parametrize("answer,preview,expected", [
    ("Feb 29, 2024", "29th of February 2024", True),
    ("February 2024", "Feb. 29, 2024", True),
    ("5 May 2021", "2021-05-05", True),
    ("2021-05-05", "5 May 2021", True),
    ("2021-05-05", "May 5, 2021", True),
    ("2021-05-05", "May 6, 2021", False),
    ("2021-05-05", "May 2021", False),
    ("2021-02-29", "29 February 2021", False),
    ("2024-02-29", "Feb 29th, 2024", True),
    ("May 5, 2021", "5 May 2020", False),
    ("May 5, 2021", "15 May 2021", False),
    ("May 5, 2021", "5–6 May 2021", True),
    ("May 5, 2021", "4–6 May 2021", False),
    ("February 2024", "Feb. 2024", True),
    ("1 February 2024", "Feb. 2024", False),
    ("February 2024", "Feb. 2024.5", False),
    ("February 2024", "Feb. 2024%", False),
    ("2", "two thirds", False),
    ("2", "two-fifths", False),
    ("2", "two halves", False),
    ("2", "two hundredths", False),
    ("2", "two seventieths", False),
    ("2", "two ½", False),
    ("2", "two dozen", False),
    ("2", "two whole apples", True),
    ("7", "seven and one half", False),
    ("7", "seven and three quarters", False),
    ("7", "seven and two-thirds", False),
    ("7", "seven and 1/2", False),
    ("1981 to 1985", "1981 to 1985.5", False),
    ("1981 to 1985", "1981 to 1985%", False),
    ("1981 to 1985", "-1981–1985", False),
    ("1981 to 1985", "1981–1985 per year", False),
    ("1985", "1981–1985%", False),
    ("1st", "first quarter", True),
    ("2nd", "second half", True),
    ("1st", "twenty-first quarter", False),
    ("1st", "first / second", False),
    ("7", "100 and seven people", False),
    ("7", "1,000 and seven people", False),
    ("7", "100 AND   seven people", False),
    ("7", "seven and 1 half", False),
    ("7", "seven riders", True),
    ("7", "seven.5 riders", False),
    ("1", "one,000", False),
    ("7", "seven, not eight", True),
    ("7", "seven.", True),
    ("7", "one.seven", False),
    ("7th", "seventh.5", False),
    ("12 USD", "$12", True),
    ("12 USD", "US$12", True),
    ("12 USD", "USD 12", True),
    ("12 USD", "CAD $12", False),
    ("12 USD", "Canadian $12", False),
    ("12 USD", "Canadian dollars: $12", False),
    ("12 USD", "Canadian dollars (CAD): $12", False),
    ("12 USD", "Australian dollar – $12", False),
    ("12 USD", "$12 dollars (CAD)", False),
    ("12 USD", "$12 million Canadian dollars", False),
    ("12 USD", "Canadian dollars: $12, US dollars: $12", True),
    ("12 USD", "Hong Kong dollars: $12", False),
    ("12 USD", "C $12", False),
    ("12 USD", "USD: $12", True),
    ("12 USD", "$12 CAD", False),
    ("12 USD", "$12 (AUD)", False),
    ("12 USD", "$12 in HKD", False),
    ("12 USD", "$12 Canadian dollars", False),
    ("12 USD", "CAD $12, then US$12", True),
    ("12 million USD", "NZD $12 million", False),
    ("12 million USD", "$12 million SGD", False),
    ("12 USD", "EUR $12", False),
    ("1985", "1980-1985", True),
    ("1985", "-1985", False),
    ("City, State (formerly Town, Country)", "Town, Country", True),
    ("City, State (formerly Town, Country)", "City alone", False),
    ("10 x 14 cm (acceptable range: [9-11] x [13-15] cm)", "Dimensions10 × 14 cms", True),
    ("10 x 14 cm (acceptable range: [9-11] x [13-15] cm)", "item10 × 14 cms", False),
    ("10 x 14 cm (acceptable range: [9-11] x [13-15] cm)", "Dimensions10 × 17 cms", False),
    ("7", "twenty-seven riders", False),
    ("7", "seven million", False),
    ("7", "seven percent", False),
    ("7", "seven and a half", False),
    ("7th", "| 7 | miles |", False),
    ("7th", "Rank 7.", True),
    ("7th", "Rank: 7", True),
    ("7th", "Rank 1 | Score 7 |", False),
    ("7th", "Rank | Score 7.", False),
    ("7th", "Rank 7.3", False),
    ("7th", "Results: Notes: 7.", False),
    ("1", "one billionth", False),
    ("1", "one lakh", False),
    ("1", "one lakhth", False),
    ("2", "two trillionths", False),
    ("2", "two crores", False),
    ("1", "one quadrillion", False),
    ("1", "one and twenty", False),
    ("20", "one and twenty", False),
    ("21", "twenty-one", True),
    ("1", "one and 20", False),
    ("12 USD", "Namibian dollars: $12", False),
    ("12 USD", "NAD $12", False),
    ("12 USD", "Zimbabwean dollars: $12", False),
    ("12 USD", "ZWD $12", False),
    ("12 USD", "$12 East Caribbean dollars", False),
    ("12 USD", "US dollars: $12", True),
    ("12 dollars", "$12 k", False),
    ("12 dollars", "$12/day", False),
    ("12 dollars", "-$12", False),
    ("7", "seven/eight", False),
    ("7", "seventh floor", False),
    ("7th", "seventh floor", True),
    ("7th", "7 miles", False),
    ("42", "forty-two", True),
    ("8 kilometers", "8 km", True),
    ("8 kilometers", "8 km/h", False),
    ("8 kilometers", "8 km²", False),
    ("8 kilometers", "-8 km", False),
    ("8 kilometers", "8 km per hour", False),
    ("12 dollars", "$12", True),
    ("12 dollars", "$12 million", False),
    ("12 dollars", "$120", False),
    ("The École de Paris", "Ecole de Paris", True),
    ("The École de Paris", "Ecole", False),
    ("1981-1985", "1981 to 1985", True),
    ("1981-1985", "1981 and 1985", False),
    ("1981", "- **1981** Education", True),
    ("1981", "- 1981", False),
    ("8 x 9 in tiles", "8 tiles by 9 tiles", True),
    ("8 x 9 in tiles", "8 tiles by 8 tiles", False),
])
def test_preview_equivalence(answer, preview, expected):
    from lexbench_websearch.scoring import factual_evidence

    case = dict(reference_answer=answer, answer_match_rule="published-answers/3")
    assert bool(factual_evidence(case, [{"url": "https://example.org", "snippet": preview}])["answer_in_preview_5"]) is expected


def test_preview_policy_and_field_isolation():
    from lexbench_websearch.scoring import factual_evidence

    case = dict(reference_answer="May 8, 2021", answer_match_rule="published-answers/2")
    row = {"url": "https://example.org", "snippet": "8 May 2021"}
    assert not factual_evidence(case, [row])["answer_in_preview_5"]
    case["answer_match_rule"] = "published-answers/3"
    assert not factual_evidence(case, [dict(row, title="8 May", snippet="2021")])["answer_in_preview_5"]


@pytest.mark.parametrize("preview, expected", [
    ("Dimensions10 × 14 cms", True), ("Dimensions9 × 15 cm", True),
    ("Dimensions10 × 16 cms", False), ("Dimensions10 × 14 cm²", False),
])
def test_cited_dimensions_in_previews(preview, expected):
    from lexbench_websearch.scoring import factual_evidence

    answer = "10 x 14 cm (acceptable range: [9-11] x [13-15] cm)"
    case = dict(reference_answer=answer + "[1]", answer_match_rule="published-answers/3",
                answer_derivation=dict(kind="terminal-citation-metadata", reference=answer + "[1]",
                                       derived_answer=answer, qualification="catalog entry",
                                       sources=[dict(url="https://records.test/card", excerpt=answer)]))
    result = factual_evidence(case, [dict(url="https://example.org", title=preview)])
    assert bool(result["answer_in_preview_5"]) is expected


@pytest.mark.parametrize("text, expected", [
    ("six riders", True), ("seven riders", True), ("eight riders", True),
    ("five riders", False), ("nine riders", False), ("twenty-seven", False),
    ("seven.5", False), ("seven,000", False), ("seven hundred", False), ("seven million", False), ("seven percent", False),
    ("seven and one half", False), ("seven eighths", False), ("minus seven", False),
])
def test_written_counts_use_declared_range(text, expected):
    from lexbench_websearch.scoring import factual_evidence

    case = dict(reference_answer="7 (acceptable range: anything between 6 and 8)",
                answer_match_rule="published-answers/3")
    result = factual_evidence(case, [dict(url="https://example.org", title=text)])
    assert bool(result["answer_in_preview_5"]) is expected

@pytest.mark.parametrize("text", ["5–7 April 2023", "April 5–7, 2023", "Apr. 5th - 7th, 2023"])
def test_only_explicit_shared_month_endpoints(text):
    from lexbench_websearch.scoring import factual_evidence

    for day in (4, 5, 6, 7, 8):
        case = dict(reference_answer=f"2023-04-{day:02}", answer_match_rule="published-answers/3")
        assert factual_evidence(case, [dict(title=text, url="https://records.test")])["answer_in_preview_5"] == (day in (5, 7))


@pytest.mark.parametrize("unit", ["USD", "dollars"])
@pytest.mark.parametrize("text, expected", [
    ("USD 12", True), ("12 USD", True), ("12 dollars", True), ("12 US dollars", True),
    ("US dollars 12", True), ("$12 USD", True), ("$12 USD/day", False),
    ("£12 USD", False), ("CAD$12 USD", False),
    ("12 CAD", False), ("12 Canadian dollars", False), ("CAD 12 dollars", False),
    ("12 USD per item", False), ("12 dollars/day", False), ("12 million USD", False),
    ("12.5 USD", False), ("112 USD", False), ("12", False),
])
def test_dollar_units_preserve_the_complete_quantity(unit, text, expected):
    from lexbench_websearch.scoring import factual_evidence

    case = dict(reference_answer=f"12 {unit}", answer_match_rule="published-answers/3")
    assert factual_evidence(case, [dict(title=text, url="https://test.org")])["answer_in_preview_5"] == expected
