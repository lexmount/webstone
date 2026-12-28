# Researching Webstone Community

Copy the prompt below into a research assistant with web access. Use today's
date unless you need a historical cutoff. The [community table](../README.md#webstone-community)
is a starting point. The search requires no Webstone installation or site build.

```text
Find public work that uses Webstone or cites LexBench through [YYYY-MM-DD].
Read the previous Webstone Community table and note its cutoff. Search for
changes since then and for earlier work the table missed.

Search GitHub code, commits, issues and pull requests, Google, X, Hugging Face,
company engineering blogs, benchmark reports and papers. Try exact strings
such as "lexmount/webstone", "webstone.lexmount.io", "lexbench_webfetch",
"LexBench-Web-Fetch" and "Lexmount/LexBench-Headless-Browser". Repeat with
other track names and dataset IDs. Check external contributions to Webstone
as well as downstream repositories. Check sibling projects in the same
organization for direct use. Include them in the community table and
identify shared ownership when counting external adoption.

Open each original source. Identify the project, the component it used, what
it tested or cited, and the decision or measured result. Distinguish an
adapter from a completed run, an independent rerun from a citation, and an
upstream suite from the Webstone runner. Keep sample sizes with comparisons.
Follow forks, mirrors and syndicated posts back to the original work. Count
one project once, even if several pull requests describe it. Exclude name
collisions, unsupported claims and search hits without evidence.

Return a dated table grouped by use case. Include the project type, a project
name linked to the exact public evidence, and one sentence about its use.
For open-source projects link the GitHub star count to the implementation
repository. Keep zero stars distinct from unknown. Never substitute a vendor's
SDK or Webstone's own stars. Recheck previous links and counts before moving
the cutoff. Flag unavailable sources and search channels separately.

Summarize new, changed and removed entries with reasons. For a separate report,
summarize users, decisions and outcomes by group. Check each Hugging Face
dataset and PyPI separately, recording the download window and observation
date. Downloads are not unique users or evidence of product adoption.
Keep charts and download trends in the report.
```

Review the evidence before updating either README or the website. Each can
publish its own snapshot. Keep the two README translations in sync and check
that every source opens without signing in.
