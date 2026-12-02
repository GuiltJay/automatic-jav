# Project Summary, Bug Report, and Implementation Plan

## What this repo does

This project collects catalogue metadata from JAV.guru, MissAV, OneJAV, and JavCT, stores raw and processed CSV/JSON data, and publishes a static Astro site to GitHub Pages. Scraping runs in Docker from scheduled or manually triggered GitHub Actions workflows; the deployed site is static and has no application server.

This review assumes one scheduled run per day, occasional manual runs, and public site traffic. I reviewed the build/deploy workflows, scraper and aggregation paths, static-site code, and UI tests. The Astro build and all 8 UI tests passed; I did not run live scrapers against external sites.

## Recent UI work

- Rebuilt the overview page with current source totals and clearer catalogue navigation.
- Made navigation available on mobile and changed the generated-date status from “active” to “built.”

## Bug report

### Must fix

1. **Scraped data can execute script on the published site** (`scripts/build_index.py:114-126`, `templates/home.html:30-34`)
   - **What this is:** Scraped URLs and stream metadata are serialized into JavaScript and inserted into a `<script>` element.
   - **Problem:** `json.dumps` does not escape `</script>`, and the template marks the JSON as safe HTML. If a source supplies that text in a field, it can break out of the script when a visitor opens `home.html`.
   - **Fix:** Serialize with Jinja’s `tojson` filter, or escape `<` before inserting the JSON; add a test containing `</script><script>`.
   - **If we skip it:** A malicious or compromised source can inject script into the public site.

2. **A failed rewrite can erase the processed catalogue** (`scripts/dupe_filter.py:139-154`)
   - **What this is:** The dedupe job writes its rebuilt master CSV directly to the existing `combined.csv`.
   - **Problem:** Opening the file with mode `w` truncates it immediately. If the process is interrupted or the disk fills during the write, the previous complete catalogue is lost or left partial.
   - **Fix:** Write to a temporary file in the same directory, flush and close it, then replace the master with `os.replace`.
   - **If we skip it:** A canceled or failed run can remove historical records from later builds.

3. **Publishing workflows can race and overwrite each other** (`.github/workflows/main.yaml:3-13`, `.github/workflows/jav.yaml:1-9`)
   - **What this is:** These workflows commit generated files to `main` and deploy Pages.
   - **Problem:** Neither the daily workflow nor the standalone JAV workflow uses the shared `scraper-publish` concurrency group used by the other manual publishers. If either overlaps another publisher, both can build from the same commit; one push can be rejected or a deployment can publish older output.
   - **Fix:** Add both workflows to the same non-canceling concurrency group.
   - **If we skip it:** Overlapping runs can fail or publish inconsistent data and site files.

### Should fix

4. **UI tests can silently use an unrelated server** (`tests/test_ui.py:25-43`)
   - **What this is:** The test fixture uses port 4173 if anything is already listening there.
   - **Problem:** It does not check that the existing process serves this repository’s `docs/`; a developer or CI service on that port can cause misleading test results.
   - **Fix:** Bind the fixture’s server to an available ephemeral port and always test against that server.
   - **If we skip it:** Tests can pass or fail based on unrelated local services.

5. **Scraper and data transformation logic lacks direct automated tests** (`tests/test_ui.py`)
   - **What this is:** Current tests exercise generated pages in Chromium, but do not cover HTML parsing, URL/code extraction, deduplication, or data serialization.
   - **Problem:** A source markup change or a dedupe regression can corrupt the data before the UI tests see it.
   - **Fix:** Add small fixture-based tests for parsers and deduplication, including empty input, duplicates, malformed rows, and script-breaking text.
   - **If we skip it:** Pipeline regressions may only be discovered after publishing.

## Future implementation

1. **Protect generated output:** Fix inline JSON serialization and make master CSV writes atomic. Add regression tests before changing scraper behavior.
2. **Serialize publishing:** Add one concurrency group across every workflow that commits generated data or deploys Pages. Keep cancellation disabled so a running data update is not abandoned.
3. **Test transformations offline:** Add fixture tests for each source parser and builders so tests do not depend on third-party websites or credentials.
4. **Validate deploy artifacts:** Before publishing, verify JSON schemas, non-empty expected outputs, and that generated HTML references existing assets. Run the same validation for manual workflows.
5. **Reduce workflow drift:** Once the validations are shared, consolidate duplicated build/test/deploy steps where practical.

## Verdict

The static-site build and UI checks are healthy, but secure JSON embedding and atomic data writes should be fixed before relying on unattended public publishing.

**Not checked:** Live scraping behavior, remote source uptime/terms, GitHub Pages deployment credentials, and every individual scraper branch.
