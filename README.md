# Prospect Copilot

**Live app: [prospect-copilot.onrender.com](https://prospect-copilot.onrender.com)**

It runs on Render's free plan, so the first visit after a quiet spell takes about a minute while
the server wakes up. The demo shares one free model allowance (50 requests a day) between everyone
who uses it, and its data is wiped whenever the server restarts, so export anything you want to keep.

Prospect Copilot does the slow first hour of B2B prospecting for you. You tell it what you sell and
who you want to sell to. It goes and finds real companies that match, reads their websites, scores
each one against your ideal customer profile, and writes a short first email that opens with a
specific fact from that company's own site. Then it stops and waits for you.

Nothing gets sent. Every draft sits in a review queue until a person reads it, edits it if needed,
and approves or rejects it. Approved leads come out as a CSV you can drop into your CRM or Apollo.

It costs nothing to run. Search goes through free search engines, scraping uses plain HTTP
requests, the database is a local SQLite file, and the language model is a free model on
OpenRouter. On your own computer the only thing you need is a free OpenRouter API key. If you host
it on a server such as Render, add a free [Serper](https://serper.dev) key as well, because search
engines block searches from cloud servers (more on that [below](#search-two-ways-to-search)).

---

## What it actually does

Say you sell data consulting and you want multi-site hospital groups in India, New Zealand and the
US. Here's what happens when you press the button:

1. **Find.** For every segment and country pair it writes a few search queries ("hospital group
   India", "largest hospital chain companies in US" and so on) and runs them. Search results are
   messy: Wikipedia lists, news articles, job boards, "top 10" blog posts, directories. Most of that
   is filtered out by rules, and whatever is left gets one quick check by the language model, which
   keeps only the official websites of real companies in that segment and cleans up their names
   ("Apollohospitals" becomes "Apollo Hospitals"). It also works out where each company is
   headquartered, and companies based outside your target countries are dropped right there,
   before any time or model requests are spent on them (see
   [Only companies in your countries](#only-companies-in-your-countries)).

2. **Remove duplicates.** Website addresses are normalised (`https://www.careers.apollohospitals.com/jobs`
   becomes `apollohospitals.com`), and company names are compared loosely so "Fonterra Co-operative
   Group Ltd" and "Fonterra" count as the same company. Anything you've already seen in an earlier
   run is skipped.

3. **Read the website.** It fetches the homepage and looks for the pages that say the most about a
   company: about, locations, services. It checks each site's `robots.txt` first and leaves the site
   alone if it says no. It waits between requests, gives up on slow sites, and saves every page
   locally so it never downloads the same page twice. The full details are in
   [Where the data comes from](#where-the-data-comes-from) below.

4. **Score.** The language model reads up to 6,000 characters of that text alongside your seller
   description and your scoring rubric. It returns the segment, the country, roughly how many sites
   the company runs, signs of how digitally mature it is, the problems it probably has that your
   offer solves, anything new it's doing, a score from 0 to 100, and a sentence or two explaining
   the score.

5. **Draft.** Companies that score at or above your threshold (60 by default) get a first line and
   a three-sentence email. To save requests, this happens in the **same model request** as the
   scoring: the model scores the company and, only if it qualifies, writes the email in the same
   reply. The first line has to cite one concrete fact from their site, and the app checks that the
   fact is really on the page and stores the link to that page next to the draft, so you can verify
   it in one click. Only if a draft fails those checks (flattery such as "impressive" or "I admire",
   the wrong length, a fact that isn't on the page) or is missing is a second request made to fix
   it. Most companies cost one request.

6. **Keep a record.** Everything lands in a SQLite ledger with a status (`new`, `scored`,
   `drafted`, `approved`, `rejected`, `sent`) and timestamps, so the next run knows what you've
   already covered.

```mermaid
flowchart LR
    CFG["Your profile<br/>(icp_config.yaml)"] --> FIND
    CSV[("Optional CSV<br/>e.g. Apollo export")] --> DEDUPE
    subgraph run ["One run (run_pipeline.py)"]
        FIND["Find<br/>search + filters<br/>+ one model check per segment"] --> DEDUPE["Remove duplicates<br/>domains + fuzzy names"]
        DEDUPE --> READ["Read the website<br/>robots.txt, polite, cached"]
        READ --> SCORE["Score + draft<br/>one request,<br/>validated JSON"]
        SCORE -->|"score at or above threshold<br/>and in your countries"| DRAFT["Draft checks<br/>fact on the page,<br/>source link, 3 sentences"]
    end
    SCORE --> LEDGER[("Ledger<br/>SQLite")]
    DRAFT --> LEDGER
    LLM{{"Free model<br/>on OpenRouter"}} -.- FIND
    LLM -.- SCORE
    LLM -.- DRAFT
    LEDGER --> REVIEW["You review, edit,<br/>approve or reject"]
    REVIEW --> EXPORT["CSV for your CRM"]
```

---

## Where the data comes from

There are only two sources, and both are public:

1. **Search engine results**, used to *find* companies. Nothing about a company is taken from
   here except its website address, the page title and the short snippet under the link.
2. **The company's own website**, used to *learn about* a company. Every fact in a score or a
   draft comes from pages on the company's own domain.

The app doesn't use LinkedIn, paid databases (ZoomInfo, Crunchbase, Apollo's API), news sites or
anyone's personal data. If you upload an Apollo CSV, only the company name, website, industry and
country columns are read, and those companies then go through the same website reading as
everything else.

### Search: two ways to search

The app picks how to search by whether a `SERPER_API_KEY` is set.

**Without a key (the default): the `ddgs` library.** Searching is done with
[`ddgs`](https://pypi.org/project/ddgs/) (the library that used to be called `duckduckgo-search`).
It's a free metasearch library: it sends your query to public search engines the same way a browser
would and reads the result pages, so it needs no API key and no account. The engines used are set
by `SEARCH_BACKENDS` and default to `bing,yahoo,duckduckgo`, in that order. (DuckDuckGo on its own
was returning nothing when this was built, and some other engines return redirect links instead of
real addresses, so those are left out.) Searches are spaced about 2.5 seconds apart.

This works well from a home or office connection. It does **not** work reliably from cloud
servers. Render, Streamlit Cloud and similar hosts run in data centres whose addresses are shared
by thousands of apps, and search engines answer them with errors or empty pages. On Render we saw
more than half the searches come back empty and the rest return nothing useful.

**With a key: Serper.** [Serper](https://serper.dev) is a paid API for Google search results with
a free allowance of 2,500 searches and no credit card needed. Because it's an API made for
programs, it works the same from a server as from your laptop. A run of 3 accounts across 4
segments uses roughly 20–30 searches, so the free allowance lasts about a hundred runs. Each search
asks for 10 or 20 Google results for the right country (`gl=in` for India, `gl=nz`, `gl=us`, and so
on), and the results go through exactly the same filters below. If the key is wrong or the credits
run out, the run stops searching straight away and says so.

To use it, sign up at serper.dev, copy your API key, and add `SERPER_API_KEY=...` to `.env` (or to
your host's environment variables). Delete it again to go back to the free engines.

For each segment and country the app builds queries from your `query_templates` and `keywords`,
for example `hospital chain India` or `largest insurance company companies in US`, and asks for
15 results per query using the country's search region (`in-en` for India, `nz-en` for New
Zealand, `us-en` for the US, and so on). It runs one query per country in turn, so each segment
gets a mix of countries rather than ten results from the first one.

Each result then goes through these filters, in order:

| Filter | What it throws out |
|---|---|
| Real address | Relative or redirect links that aren't a proper `http(s)://` address |
| Blocklist | About 120 domains that are never a company's own site: Wikipedia, LinkedIn, Facebook, YouTube, Reddit, job boards (Indeed, Naukri, Seek, Glassdoor), company databases (Crunchbase, ZoomInfo, Dun & Bradstreet, Tracxn), directories (Justdial, IndiaMART, Yellow Pages, Clutch), and major news sites (Economic Times, Reuters, NZ Herald, Forbes and others). Add your own with `extra_blocked_domains`. |
| Public bodies | `.gov`, `.edu`, `.ac.xx`, `.govt.nz`, `.nic.in` and similar |
| Publisher names | Domains whose name contains words like *news*, *times*, *magazine*, *journal*, *jobs*, *directory*, *review* |
| List articles | Pages titled like "Top 10…", "List of…", "Largest … companies", "… ranked", as long as they're not a homepage |
| Already known | Anything in your ledger already, or a near-duplicate name |
| Model check | One request per segment: the model looks at the surviving results together and keeps only official sites of companies that are themselves in the segment. It drops associations, vendors that sell *to* the segment, and blogs. It also returns a clean company name and the country of headquarters. |

Search results are cached in `data/cache/search/`, keyed on the exact query, so the same query is
never sent twice.

### The website reader

The scraper is written for this project (`prospect_copilot/scrape.py`) and uses two well-known
libraries: [**requests**](https://requests.readthedocs.io) to download pages and
[**BeautifulSoup**](https://www.crummy.com/software/BeautifulSoup/) with the fast **lxml** parser
to read them. There's no headless browser. That keeps it light enough to run on a free server,
but it does mean sites that only show content after running JavaScript come back empty and get
skipped.

Here's what happens for each company, step by step:

**1. Identify itself honestly.** Every request uses this user agent:

```
Mozilla/5.0 (compatible; ProspectCopilot/0.1; B2B research; respects robots.txt)
```

**2. Ask permission.** Before touching any page on a site, it downloads that site's `robots.txt`
and checks it with Python's standard `urllib.robotparser`, using the agent name `ProspectCopilot`.

- If `robots.txt` disallows the page, the page is skipped.
- If the site answers `robots.txt` with 401 or 403 (it refuses bots outright), the whole site is
  treated as off limits. This is why some big names, such as Apollo Hospitals and Allstate, get
  skipped.
- If there's no `robots.txt` (a 404) or it can't be reached, the site is treated as open, which is
  the standard convention.

**3. Find the homepage.** It tries `https://example.com/`, then `https://www.example.com/`, then
`http://www.example.com/`, and uses the first one that answers with a real HTML page (status 200
and an HTML content type). PDFs, images and error pages are ignored.

**4. Pick the useful pages.** From the homepage it collects every link that stays on the same
company domain, is at most three folders deep, and isn't a PDF, image, login page, careers or jobs
page, or an individual blog post. Each link is scored against three kinds of page:

| Kind | Words it looks for in the link address or link text |
|---|---|
| About | about, who-we-are, our-story, company, overview, profile, corporate |
| Locations | locations, our-hospitals, hospitals, network, branches, facilities, sites, plants, offices, centres, centers, clinics, presence, where-we-are, find-us |
| Services | services, solutions, products, what-we-do, specialities, specialties, businesses, capabilities, insurance |

A match in the address counts for more than a match in the link text, and shorter addresses win
ties. It takes the best link of each kind, so at most **four pages per company**: the homepage
plus one about, one locations and one services page. Extra pages with less than 200 characters of
text are dropped.

**5. Be polite about speed.** Requests to the same site are spaced at least **one second** apart.
Each request gets 8 seconds to connect and 20 seconds to respond. If a site answers with a
temporary error (429 or 5xx) or the connection drops, it waits 2 seconds and tries again, then
4 seconds, and then gives up on that page.

**6. Turn HTML into readable text.** For each page it keeps the page title and meta description,
then removes everything that isn't content: scripts, styles, navigation menus, headers, footers,
forms, buttons, embedded frames and SVG icons. What's left is split into lines, whitespace is
tidied, tiny fragments are dropped, and lines that repeat (the same menu item or slogan on every
section) are kept only once. Each page is capped at 6,000 characters.

**7. Hand it to the model with sources attached.** The pages are joined into one block of at most
**6,000 characters**, shared evenly between the pages, and each page starts with a marker like
`[SOURCE: https://www.hcghospitals.com/corporate-history]`. Those markers are what let the draft
point to the exact page its fact came from, and the app checks afterwards that the cited fact
really appears on that page.

**8. Remember everything.** Raw HTML is saved in `data/cache/html/`, `robots.txt` files in
`data/cache/robots/`, and a note about every address in `data/cache/html_meta/`, including
addresses that failed, so a broken site isn't retried on every run. The ledger itself stores only
which pages were read (address, kind and length), not the page text.

**9. Never crash the run.** Any unexpected error while reading a site is caught, logged to
`logs/prospect_copilot.log` and saved on that company's row as `scrape_error`. The run then moves
on to the next company. Because the finder always collects a couple of spare companies per
segment, a few blocked sites don't leave you short.

---

## Getting started

You need Python 3.11 and about five minutes.

**1. Get the code and install it**

```bash
git clone https://github.com/varunb1996/Prospect-Copilot.git
cd Prospect-Copilot
python -m venv .venv
```

Activate the environment. On Windows: `.venv\Scripts\activate`. On macOS or Linux:
`source .venv/bin/activate`. Then:

```bash
pip install -r requirements.txt
```

**2. Add your OpenRouter key**

Sign up at [openrouter.ai](https://openrouter.ai/keys) and create a key. It's free. Copy the
example settings file and paste your key into it:

```bash
cp .env.example .env      # on Windows: copy .env.example .env
```

```ini
OPENROUTER_API_KEY=sk-or-v1-your-key-here
OPENROUTER_MODEL=nvidia/nemotron-3.5-super-vl:free
SERPER_API_KEY=            # optional on your own computer, needed on a server
```

`.env` is in `.gitignore`, so your keys never end up on GitHub.

**3. Open the app**

```bash
streamlit run app.py
```

Your browser opens at `http://localhost:8501`. Go to the **Run** tab, leave the defaults (3 accounts
per segment) and press **Find and score accounts**. A first run takes about eight minutes because
it's being polite to every website and to the free model. Running it again with the same settings
takes seconds, because everything it fetched or asked is cached.

---

## Using the app

At the top you'll see a little elevation chart: how many accounts were discovered, how many
websites could be read, how many were scored, and how many you've approved. Next to it is the
average score.

**Setup** is where you describe yourself and your targets: what you sell, your value proposition,
your competitors, the segments and countries to search, and the rubric used for scoring. You can
start from one of the saved profiles, edit the form, and save it as your default. If you'd rather
edit the YAML directly, that's there too.

**Run** lets you pick which segments and countries to search this time and how many accounts per
segment. You can also upload a CSV of accounts you already have (an Apollo export works as is: it
needs a company name column and a website column). The log streams live while it runs. If the free
model runs out of requests halfway through, the websites it already read are saved, and
**Finish scoring earlier accounts** picks up where it stopped.

**Review** is the main screen. Accounts are sorted by score. Open one to see why it scored the way
it did, its likely pain points, the pages that were read, and the draft. Edit the first line or the
email right there, then **Approve** or **Reject**.

**Export** gives you every approved lead as a CSV with CRM-friendly columns: company name, website,
industry, country, score and reason, number of locations, pain points, first line, email body, the
cited fact and its source link. Once you've sent the emails from your own tool, you can mark them
as sent so the ledger stays accurate.

**AI visibility** asks the model five questions a buyer in your market might type into ChatGPT or
Perplexity, and tells you whether your company or your competitors come up in the answers. It's a
quick way to see whether AI assistants know you exist.

---

## About the sample seller

The app ships with a made-up company called **Orbelkin Data Works**, a data and AI consultancy.
It's there because the scoring and the emails only make sense relative to *someone's* offer: the
model needs to know what you sell to decide whether a hospital group is a good fit and what to say
to them. Without a seller description there's nothing to score against.

So Orbelkin is a stand-in that lets you try the whole thing before you've written your own
description. The app shows a yellow notice while it's in use, because any drafts it writes will
pitch a company that doesn't exist. When you're ready for real outreach, replace it in **Setup**:
a name, one paragraph on what you sell, one sentence on the outcome you deliver, and your website.
The notice goes away once the website is no longer a `.example` address.

---

## Pointing it at a different market

Everything that's specific to a seller lives in `icp_config.yaml`. You can edit it in the app or by
hand, and nothing in the code needs to change. Here's the shape of it, with notes:

```yaml
seller:
  name: Your Company
  description: >-
    One paragraph on what you sell and how you deliver it. The model reads this
    before scoring every account, so be concrete.
  value_proposition: The outcome you promise, in one sentence.
  website: yourcompany.com        # used by the AI visibility check
  competitors: [Competitor A, Competitor B]

segments:                         # who to look for
  - name: Manufacturers
    keywords: [manufacturing company plants, industrial manufacturer]   # what gets searched
  - name: Insurers                # keywords default to the segment name if you leave them out

countries: [India, New Zealand, US]

scoring_rubric:                   # points per criterion; ideally they add up to 100
  - criterion: Multi-site
    weight: 30
    description: Operates several plants, branches or regional offices.
  - criterion: Segment fit
    weight: 25

min_score_for_outreach: 60        # below this, no draft is written
strict_geography: true            # drop companies headquartered outside `countries`
targets_per_segment: 10           # default number of accounts per segment

discovery:                        # optional fine-tuning
  query_templates: ["{keyword} {country}", "largest {keyword} companies in {country}"]
  results_per_query: 15
  extra_blocked_domains: [some-directory.com]
  llm_triage: true                # the model check that throws out non-company results
```

Two more examples live in `configs/`:

- `data_ai_consultancy.yaml`: a boutique data consultancy selling to retail chains, logistics
  firms and food distributors in Australia and the UK.
- `saas_tool.yaml`: a shift-scheduling SaaS selling to restaurant groups, aged care providers and
  gym chains in the US, Canada and Australia.

Load either one from **Setup** to see how different the results look.

### Only companies in your countries

With `strict_geography: true` (the default, and the "Only companies headquartered in these
countries" box on **Setup**), a company has to be headquartered in one of your target countries to
get through. Searching "hospital group India" happily turns up a Malaysian group with Indian
hospitals; without this rule it would lose only the 15 geography points and could still qualify.

The country is checked twice:

1. **After search.** The same model request that weeds out news sites and directories also says
   where each company is headquartered. Companies based elsewhere are dropped there and then, so no
   time is spent reading their website and no model request is spent scoring them. The pipeline
   moves on to a spare company instead.
2. **After scoring.** The score also records the headquarters country, read from the company's
   own website. If that turns out to be outside your countries (this catches CSV imports and
   anything the first check got wrong), the company is kept in the ledger with its score and a note
   saying why, but gets no draft and doesn't count towards your accounts per segment.

Country names are matched loosely, so "US", "USA" and "United States of America" are the same, as
are "NZ" and "Aotearoa New Zealand". If the headquarters can't be worked out, the company is given
the benefit of the doubt. Set `strict_geography: false` to go back to geography only costing points.

---

## The free tier, honestly

Free OpenRouter models come with limits. On a free account you get **50 model requests a day**
(1,000 if you've ever bought $10 of credit) and about 20 a minute. You can see how many you have
left today on your [OpenRouter activity page](https://openrouter.ai/activity).

A run costs about one request per segment for the search check, plus usually one per company,
since scoring and drafting share a single request. A second request is only needed when a draft
fails its checks. A run of 3 accounts across 4 segments takes about 16 requests. The AI visibility
check uses six. On the free 50-a-day allowance that's two or three runs of that size a day; a
one-time $10 top-up on OpenRouter raises the free-model allowance to 1,000 a day (the free models
still cost nothing, so the credit stays in your account). The app waits and retries when the model says it's busy, falls back to other free
models if one is overloaded, and caches every answer, so rerunning the same accounts costs nothing.

Free model names change from time to time. If yours disappears, pick another one ending in
`:free` from [this list](https://openrouter.ai/models?max_price=0) and change `OPENROUTER_MODEL`.
No code changes needed.

---

## Running it from the command line

The whole pipeline works without the UI too, which is handy for scheduled runs:

```bash
python run_pipeline.py --limit 3                                   # every segment, 3 accounts each
python run_pipeline.py --segments "Insurers" --countries India US  # a narrower run
python run_pipeline.py --config configs/saas_tool.yaml --limit 5   # a different profile
python run_pipeline.py --csv apollo_export.csv --no-discovery      # only your own list
python run_pipeline.py --resume                                    # finish scoring after a quota stop
```

At the end it prints one line per account with its score and what happened to it.

---

## Deploying on Render

This repo's own copy runs at [prospect-copilot.onrender.com](https://prospect-copilot.onrender.com).
The repo includes a `render.yaml`, so Render can set up your own copy from it.

1. Push the code to GitHub (your `.env`, the caches and the lead database are ignored and stay on
   your machine).
2. In [Render](https://dashboard.render.com), choose **New > Blueprint** and pick the repository.
3. Render reads `render.yaml` and asks for `OPENROUTER_API_KEY` and `SERPER_API_KEY`. Paste both;
   they're stored as secrets in Render, never in the repo. The Serper key is what makes search
   work on Render (see [Search: two ways to search](#search-two-ways-to-search)).
4. Wait for the build, then open the URL Render gives you.

If you set the service up before Serper support existed, Render won't ask for the new key. Add it
yourself: open the service, go to **Environment**, add `SERPER_API_KEY` with your key, and save.
Render redeploys with it.

Two things to know about Render's free plan: the service goes to sleep after 15 minutes without
visitors and takes about a minute to wake up, and its disk is wiped on every restart or redeploy.
That means the ledger and caches start fresh each time. Export your approved leads before you walk
away, or move the ledger to a hosted database if you start using this daily.

It also runs on Streamlit Community Cloud: point it at `app.py` and paste your key into the app's
**Secrets** (see `.streamlit/secrets.toml.example`). The app reads Streamlit secrets first and
environment variables second, so the same code works in both places.

---

## When things go wrong

**A website was skipped with "homepage unreachable or disallowed".** Some sites block automated
visitors outright, or their `robots.txt` asks bots to stay away. The app respects that and moves on
to the next company. That's why it always finds a couple of spare companies per segment.

**"Web search isn't working from this server".** Search engines often block requests coming from
cloud hosts like Render, because those addresses are shared by thousands of apps. The app notices
quickly: each failed search is retried once after two seconds, and once four searches in a row fail
(or most of them do), it stops searching and processes whatever it already found. Searches that
fail are never cached, so they don't spoil later runs. The fix on a server is a free Serper key
(`SERPER_API_KEY`). Without one, upload a CSV of companies and tick "Only process the CSV", or run
the search on your own computer, where it works normally.

**"Serper rejected the API key" or "out of credits".** Copy the key again from your serper.dev
dashboard and check there are credits left. To go back to the free engines, remove
`SERPER_API_KEY`.

**"Daily free quota exhausted".** You've used your 50 requests for the day. Everything read so far
is saved. Come back tomorrow and press **Finish scoring earlier accounts** (or run
`python run_pipeline.py --resume`).

**The search found odd companies.** Add better search phrases under `keywords` for that segment,
or add the offending sites to `extra_blocked_domains`. Results are cached per query, so changing
the phrases is what triggers a fresh search.

**Empty answers from the model.** Some free models "think" before answering and can use up their
whole budget doing it. Thinking is turned off by default for that reason
(`OPENROUTER_REASONING=off`). If a particular model still struggles, switch to another free one.

**Everything is logged** to `logs/prospect_copilot.log`, including which sites were skipped and why.

---

## How the code is organised

| File | What it does |
|---|---|
| `app.py` | The Streamlit app |
| `run_pipeline.py` | Command-line entry point |
| `prospect_copilot/config.py` | Reads, validates and saves the profile YAML |
| `prospect_copilot/discover.py` | Search queries, result filtering, the model check, CSV import |
| `prospect_copilot/dedupe.py` | Website normalisation and fuzzy name matching |
| `prospect_copilot/scrape.py` | robots.txt, polite fetching, page discovery, text cleaning |
| `prospect_copilot/enrich.py` | Research and scoring prompt plus its validated output |
| `prospect_copilot/personalize.py` | The draft and the checks it has to pass |
| `prospect_copilot/aeo.py` | The AI visibility check |
| `prospect_copilot/llm.py` | OpenRouter client: JSON validation, one retry, backoff, fallbacks, cache |
| `prospect_copilot/ledger.py` | The SQLite ledger |
| `prospect_copilot/pipeline.py` | Runs the stages in order; one broken site never stops a run |
| `prospect_copilot/ui_theme.py` | The app's look |

Each stage is a plain Python function with simple inputs and outputs. If you'd rather orchestrate
it with [n8n](https://n8n.io), that works well: a schedule trigger, an *Execute Command* node per
stage (or a small HTTP wrapper around them), a database node for the ledger, and a Slack or email
node that pings someone when drafts are waiting. The Python stays the same; n8n just takes over
the job `pipeline.py` does now.

---

## Tests

```bash
pytest -q
```

The tests cover website normalisation and duplicate detection, loading and validating profiles
(including the shipped examples), search result filtering and CSV import, and the model client's
JSON handling: pulling JSON out of messy replies, the single retry, and the cache. They don't call
the network, so they run in a couple of seconds.

---

## A note on being a good citizen

This tool reads public company websites, slowly, and only where `robots.txt` allows it. It doesn't
collect personal data about individuals, and it never sends email. Keep it that way: review every
draft, follow the anti-spam rules in the countries you're writing to, and give people an easy way
to say no.

---

## License

Released under the [MIT License](LICENSE). You're free to use, change and share it, including
commercially, as long as the copyright notice stays with the code.
