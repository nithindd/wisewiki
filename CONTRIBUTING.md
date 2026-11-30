# Contributing

Thanks for helping! The project tries to stay small and dependency-free.

## Ground rules
- **Standard library only** in the `wisewiki/` package. Optional extras, such as `pypdf`, must stay optional.
- **No CDNs** in the viewer. It has to work offline.
- **Bookkeeping in code, prose by the LLM.** Links, index, log, hubs and frontmatter must stay correct even with a weak model.
- **Nothing outright deleted.** Anything destructive goes through the trash and can be restored.
- **Private stays private.** Any new code path that sends text to a model must go through `Router`, so private topics and budgets are respected.

## Where code goes
- One module per area in `wisewiki/`; `docs/ARCHITECTURE.md` §2 lists them by layer.
- A module may import only modules listed **before** it in `MODULES` (`wisewiki/__init__.py`). If two need each other, import inside the function that needs it. `tests` checks this.
- An operation on a notebook is a method on that area's service class (a `VaultService`, reached as `vault.<name>`). Add a module-level function with the vault first only to keep an existing name working.
- New modules go into `MODULES` at the right layer, and the package re-exports their names automatically.

## Running the tests
```bash
python3 -m unittest discover -s tests -v
```
The tests start a fake LLM server (`tests/fake_llm.py`) that speaks the Ollama, OpenAI-compatible and Anthropic formats, so they need no model and no API key. CI runs them on Linux, macOS and Windows with Python 3.9 and 3.12.

## Trying the viewer against a fake model
```bash
WISEWIKI_HOME=/tmp/wisewiki-dev python3 wisewiki.py serve
```
`WISEWIKI_HOME` keeps your real notebooks, keys and usage record out of the way.

## Pull requests
- Add or update a test for any behavior change.
- Update the README, `docs/ARCHITECTURE.md` and `CHANGELOG.md` when you change user-facing behavior.
