# Community research

Copy the prompt below into a research assistant with web access. Use today's
date unless you need a historical cutoff. The [community table](../README.md#community)
is a starting point. The search requires no Webstone installation or site build.

```text
Find public work that uses Webstone or cites LexBench through [YYYY-MM-DD].
Read the previous community table and note its cutoff. Search for
changes since then and for earlier work the table missed.

Search GitHub code, commits, issues and pull requests, Google, X, Hugging Face,
news outlets, company blogs, benchmark reports and papers. Search news in
multiple languages by paper title, arXiv ID, author names and key results.
Follow links to the original article and check its date, outlet and cited
experiment. List reporting under News and keep it separate from citations
in catalogs and independent replications. Count syndicated copies once. Try exact strings
such as "lexmount/webstone", "webstone.lexmount.io", "lexbench_webfetch",
"LexBench-Web-Fetch" and "Lexmount/LexBench-Headless-Browser". Repeat with
other track names and dataset IDs. Check external contributions to Webstone
as well as downstream repositories. Check sibling projects in the same
organization for direct use. Include them in the community table and
identify shared ownership when counting external adoption.

Read open and closed issues, PRs, comments and linked follow-ups in both
lexmount/webstone and lexmount/webstone-site. Read the full PR bodies,
including measurement tables in fixes and links from result submissions.
Identify the project behind each contribution. A personal account or a fix
to Webstone alone does not qualify as a separate directory entry.
Link the implementation and the latest evaluation request together. Separate
requests, adapter tests, sample runs and published comparisons. Include
tooling and packaging contributions separately from downstream adoption.

Open each original source. Identify the project, the component it used, what
it tested or cited, and the decision or measured result. Distinguish an
adapter from a completed run, an independent rerun from a citation, and an
upstream suite from the Webstone runner. Keep sample sizes with comparisons.
Follow forks, mirrors and syndicated posts back to the original work. Count
one project once, even if several pull requests describe it. Exclude name
collisions, unsupported claims and search hits without evidence.

Group the dated entries by their primary use. Count each entry once. Report
projects and publications separately. Use the same list to
calculate the totals in the summary, illustration and directory. Replace
outdated summaries and images when the list changes. Include the project type, a project
name linked to the exact public evidence, and one sentence about its use.
For open-source projects link the GitHub star count to the implementation
repository. Keep README summaries in plain text and links in the expanded
tables. Keep zero stars distinct from unknown. Never substitute a vendor's
SDK or Webstone's own stars. Recheck previous links and counts before moving
the cutoff. Flag unavailable sources and search channels separately.

Summarize new, changed and removed entries with reasons. For a separate report,
summarize users, decisions and outcomes by group. Check each Hugging Face
dataset and PyPI separately, recording the download window and observation
date. Name the repositories included in each total and verify the sum.
Downloads are not unique users or evidence of product adoption.
Keep charts and download trends in the report.
```

Check the English and Chinese READMEs, the website and the community report
against the same dated list, including News. Verify every source without
signing in. Keep the research process independent of the build.
