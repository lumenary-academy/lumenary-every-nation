# Lumenary Every Nation

Lumenary Every Nation translates [Lumenary Scientia](https://scientia.lumenary.academy), the free and open-source sciences division of [Lumenary Academy](https://lumenary.academy), into the world's languages. It has three parts:

- **`every-nation`**, a command you run on your own computer. It uses the Claude subscription you already pay for, through the official Claude Code CLI, to draft translations of lessons that are waiting. It then opens pull requests from your own GitHub account.
- **Corrections.** Every translated page on the site has a "Suggest a correction" link. It opens an issue here, which is routed to the experts for that language.
- **Language experts.** These are volunteers who speak a language well. They accept or reject corrections, and they review translation pull requests. Only an expert's review can raise a translation above `machine-draft`.

English is always the source. When an English lesson changes, its translations are marked out of date, and new jobs appear automatically. The main repository's side of all this is described in [docs/i18n/every-nation.md](https://github.com/lumenary-academy/lumenary-scientia/blob/main/docs/i18n/every-nation.md).

## Before you donate: the terms

Lumenary Every Nation is an independent project. It is **not affiliated with or endorsed by Anthropic**.

Using your subscription this way is your own use of Claude Code, under your own account. Read [Anthropic's Consumer Terms](https://www.anthropic.com/legal/consumer-terms) and [Usage Policy](https://www.anthropic.com/legal/aup), and decide for yourself. Lumenary Academy has **not yet received confirmation** from Anthropic that donating subscription capacity this way is welcome. If you are unsure, don't run it. You can still help with corrections or as a language expert.

- **Do not use an Anthropic API key.** The API bills per token, and a whole curriculum adds up fast. `every-nation` refuses to run with one. It removes every variable that would select an API key, auth token, cloud provider or gateway, and it checks that Claude Code is logged in with a claude.ai subscription.
- **Nothing is pooled or relayed.** There are no shared accounts and no central server, and no credentials are collected. Each pull request comes from your own GitHub account, and its translation came from your own subscription.
- **It stops at your usage limit.** When Claude Code reports a limit, `every-nation` records when it resets and stops cleanly. It does not try to work around the limit.
- **Your drafts are AI drafts.** Every pull request is marked `machine-draft` and says which model made it. None of it should be relied on until a language expert has reviewed it.

## Install

You need:
- Python 3.10 or later;
- git;
- the [GitHub CLI](https://cli.github.com/), logged in with `gh auth login`;
- [Claude Code](https://docs.claude.com/en/docs/claude-code), logged in with your Claude Pro or Max subscription.

```bash
pipx install git+https://github.com/lumenary-academy/lumenary-every-nation
every-nation doctor
```

`every-nation doctor` checks that:
- git, gh and Claude Code are installed;
- Claude Code uses your subscription and not an API key;
- you are logged in to GitHub;
- the job list can be read.

## Use

```bash
every-nation jobs --lang hi            # what is waiting in Hindi
every-nation run --lang hi --dry-run   # translate one job into ./every-nation-dry-run; claim nothing, open nothing
every-nation run --lang hi             # translate one job and open a pull request from your fork
every-nation run --lang hi --max-jobs 5
every-nation revise --lang hi          # apply corrections that experts have accepted
every-nation status                    # what this computer has done, and any usage limit
```

A dry run still uses your subscription, but nothing leaves your computer.

### What a run does

1. **Reads the job list.** The list is `jobs.json` on the main repository's `translation-jobs` branch, regenerated whenever English content changes. Interface strings and glossaries come first, then course pages, then the first levels of every subject. Within each of those, higher-ranked languages come first. The main repository's `content/registry/language-priority.json` ranks languages by population: the number of speakers from Unicode CLDR, most first, with the continents and the number of countries where the language is official only breaking ties (Lumenary's rule since 2026-12-01: "What we build should follow population"). That file also sets the order in which new languages are added: French, Urdu, Bengali, Portuguese and Russian are next.
2. **Claims the job.** It opens a draft pull request from your fork, so two volunteers don't translate the same job. If a run is interrupted, its draft keeps the claim until you resume.
3. **Translates and checks.** It asks Claude for the translation as plain text, with no tools, no file access and no saved session. The validator checks the result against the English. An independent review pass follows, then any fixes, then the validator again.
4. **Submits or releases the job.** If everything passes, it commits the files and marks the pull request ready. If it can't produce a valid translation, it closes the draft and frees the job.

### What the validator checks

Errors block submission. Warnings are listed in the pull request for the reviewer.

- **Lessons (MDX):**
  - the same frontmatter keys, with non-translatable values unchanged, and a well-formed `translation` block (`status: machine-draft`, `source: en`, `sourceHash`);
  - the same sequence of components, with the same non-translatable attributes;
  - identical maths and code blocks;
  - inline code and link URLs kept;
  - no stray `{`, `}` or `<` that would break MDX;
  - a warning for paragraphs that look untranslated.
- **Exercises:** only prose fields change. The exercise ids, option ids, feedback `match` values and hint counts stay the same, and so do the maths, inline code and URLs in each string.
- **Course pages, interface strings and glossaries:** each is checked against its own expected shape.

## Corrections and language experts

- **Suggest a correction** from any translated page, or with the [correction form](https://github.com/lumenary-academy/lumenary-every-nation/issues/new?template=correction.yml). The issue is labelled with its language, and that language's experts are mentioned. An expert replies `/accept` or `/reject` with a reason. Accepted corrections become `every-nation revise` jobs. An expert can also fix the problem directly in a pull request to the main repository.
- **Become a language expert** with the [application form](https://github.com/lumenary-academy/lumenary-every-nation/issues/new?template=expert-application.yml). Say:
  - which languages and regions you know;
  - whether you review the language, the subject matter or both (mathematics, computing, engineering, the sciences);
  - your experience.

  Maintainers add accepted experts to [`experts.json`](experts.json), which is public. The project does not verify credentials and will not claim to. Reviews are public and attributable, and you may withdraw at any time.
- **A mistake in the English** is fixed in English first, in the [main repository](https://github.com/lumenary-academy/lumenary-scientia/issues).

## Developing

```bash
python -m unittest discover -s tests -v       # fake claude and gh: no network, no accounts
python -m every_nation.experts experts.json   # check experts.json
node --test .github/scripts/                  # the correction-routing script
```

## Licence

Code: Apache-2.0 (see [LICENSE](LICENSE)). Translations submitted to Lumenary Scientia are published under its content licence, CC BY-SA 4.0.
