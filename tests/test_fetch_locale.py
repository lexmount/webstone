import unittest
from dataclasses import replace

from harness.web_fetch.providers import build_provider
from lexbench_webfetch.models import EvalCase
from lexbench_webfetch.stable_tasks import evaluate_stable_task


class PageLanguageTests(unittest.TestCase):
    page = EvalCase(
        "guide",
        "Guide",
        "https://example.org/#/en",
        "docs",
        [],
        track="dynamic",
        target_language="en-US",
    )

    def test_native_locale_is_part_of_navigation_not_an_answer_transform(self):
        browser = build_provider(
            "browser", dict(type="moli_webfetch", uniform_native_parameters=True)
        )
        argv = browser.native_cli_command(self.page)
        self.assertEqual(argv[-3:], ["--accept-lang", "en-US,en", self.page.url])
        self.assertNotIn("--eval", argv)
        for case in [
            replace(self.page, target_language=""),
            replace(self.page, track="risk_control"),
        ]:
            self.assertNotIn("--accept-lang", browser.native_cli_command(case))
        with self.assertRaises(ValueError):
            browser.native_cli_command(replace(self.page, target_language="en-US,fr"))

    def test_extra_page_content_does_not_replace_required_titles_or_fail_a_minimum(self):
        contract = dict(
            schema="named_link",
            version=1,
            hosts=["example.org"],
            entry_path="/en/products/[^/?#]+",
            minimum_records=2,
            stable_text_anchors=[dict(id="heading", alternatives=["Our products"])],
            title_exclusion_patterns=["Get started"],
        )

        def grade(names, title="Our products"):
            body = "".join(f'<a href="/en/products/{i}">{s}</a>' for i, s in enumerate(names))
            return evaluate_stable_task(
                f"<main><h1>{title}</h1>{body}</main>",
                contract,
                "https://example.org/",
                representation="html",
            )

        passing = grade(["Phone", "Rooms", "Meetings", "Get started"])
        self.assertTrue(passing["stable_task_pass"], passing["stable_task_errors"])
        self.assertEqual(passing["stable_unique_record_count"], 3)
        self.assertFalse(grade(["Phone", "Get started"])["stable_task_pass"])
        missing = grade(["Phone", "Rooms", "Meetings"], "Other heading")
        self.assertTrue(missing["stable_structure_pass"])
        self.assertFalse(missing["stable_content_pass"])

    def test_worker_receives_the_same_locale_in_both_modes(self):
        for native in (False, True):
            worker = build_provider(
                "local", dict(type="subprocess_jsonl", uniform_native_parameters=native)
            )

            def request(case, worker=worker):
                return worker.worker_request(case, 45, None, None, None)

            self.assertEqual(request(self.page)["locale"], "en-US")
            self.assertNotIn("locale", request(replace(self.page, target_language="")))

    def test_mixed_language_cohort_freezes_distinct_calls_without_reference_text(self):
        from harness.web_fetch.native_routes import NativeRouteLedger, native_input

        english = replace(
            self.page,
            track="challenge",
            expected_any=["secret reference"],
            source_benchmark={"input_media_kind": "html_page"},
        )
        default = replace(english, id="other", target_language="")
        browser = build_provider(
            "browser", dict(type="moli_webfetch", uniform_native_parameters=True)
        )
        ledger = NativeRouteLedger([english, default], [browser])
        self.assertEqual(len(ledger.cells), 2)
        self.assertEqual(native_input(english).expected_any, [])
        self.assertEqual(native_input(english).target_language, "en-US")
        self.assertEqual(
            sum("--accept-lang" in c["request_parameters"]["argv"] for c in ledger.cells.values()),
            1,
        )
