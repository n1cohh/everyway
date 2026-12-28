# Contributing

```bash
pip install -e . pytest ruff mypy stripe slack_sdk google-api-python-client
pytest -q && ruff check . && mypy
```

## Add a service

A service is one file in `everyway/apps`. Each operation is written once and served both as the real HTTP route
and as an MCP tool.

```python
app = Linear("linear", "/linear/")          # a subclass of App that words its own errors

@app.op("issues.create", "POST", "/linear/issues", "Create an issue.", required=("title",))
def create(w, p):
    id = w.new_id("iss_")
    w.effect("issue", id, f"issue created: {p['title']}")
    return w.put("linear.issues", id, {"id": id, "title": p["title"]})
```

Then add it to `default_apps()` in `everyway/runner.py`. A few rules keep the explorer working:

- Read and write only through `w.get`, `w.all`, `w.put`, `w.update` and `w.delete`. That is how Everyway learns
  which call depends on which row.
- Call `w.effect` for anything a person outside would notice.
- Take time from `w.now` and ids from `w.new_id`, never from the clock or at random.
- Give the operation a `rival` sentence if a colleague could plausibly do the same thing first.
- Register texts that outsiders can write in `app.outsiders`, so strangers' orders get planted there.
- If you leave a parameter out, leave it undeclared. It will be reported as not modelled, which is better than
  pretending.

Add a test that uses the service's official package.

## Add a mishap

Derive it in `derive()` in `everyway/twists.py`, make it happen in `Universe`, and name it in `report.html`. It must
be possible for a careful agent to survive it. Show that by keeping `everyway demo careful --pairs 100` free of harm.

## Add a scenario

Put it in `everyway/scenarios` and add it to `ALL`. Goals describe the end; limits must hold after every single call.
Add a small script that completes it to `tests/test_explore.py`.
