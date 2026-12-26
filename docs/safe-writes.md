# Testing tools that write

By default vetto calls no tool that may write. So `create_note`, `delete_note` and every tool whose name does not say what it does are SKIPPED. This page is about testing them without harm.

There are three ways. The first is the one for most people.

| | What vetto may call | Where to use it |
|---|---|---|
| `--sandbox account` | Tools that create, update or delete **one** item, and only on items vetto made itself in this run | A test account, or a server you run with test data |
| `--sandbox ci-ephemeral` | Every tool, with every kind of input | A CI job that starts the server itself and throws the data away |
| `--allow-side-effects --allow-destructive` | Every tool, with every kind of input | A copy you can lose. vetto prints a warning |

The same in `vetto.yaml`: `safety.sandbox: account`, `safety.sandbox: ci-ephemeral`, `safety.allow_side_effects: true`.

## Look first: `vetto plan`

```bash
vetto plan "python server.py"
vetto plan "python server.py" --sandbox account
```

`vetto plan` starts the server and reads its lists. It calls no tool, reads no resource and gets no prompt. Then it says which tools a scan would call, how often, and why it may:

```
vetto started the server and asked what it offers. It called no tool, read no resource and got no prompt.
A scan would make up to 66 tool calls, to 5 of 5 tools.
Reads: 2 tools
  get_document       44 calls  with 'document_id' from the answer of list_documents, 'document_id' from the answer of create_document
  list_documents     18 calls
Writes: 2 tools
  create_document     1 call   only items that vetto makes itself in this run, with names that start with vetto-test
  update_document     1 call   only items that vetto makes itself in this run; with 'document_id' from the answer of create_document
Deletes: 1 tool
  delete_document     1 call   only items that vetto makes itself in this run; with 'document_id' from the answer of create_document
Other requests: 1 tools/list, 1 resources/list, 1 resources/templates/list, 1 prompts/list
Also:
  a call that looks like a fail is sent once more, to a newly started server (up to 40).
  vetto reads again what does not show up at once, for up to 5 seconds.
  some messages that break the rules of MCP on purpose. They call only tools that read.
Every argument: vetto plan 'python server.py' --sandbox account --details
```

Some calls need a value that only an answer can give. The plan names it: *with 'note_id' from the answer of list_notes*. `--details` prints every argument of every call. It takes the same input as `vetto scan`: a command, a package, a URL, a folder, a client config or `vetto.yaml`.

A scan never makes a call that the plan did not name. What it may repeat stands under `Also`. A time limit can only make it shorter.

## A test account: `--sandbox account`

Use an account made for testing. vetto takes care, but it cannot know what a server does behind a tool: a `create_note` may send an e-mail that neither its name nor its description mentions.

**What vetto writes** starts with `vetto-test-` and a number for this run, so you can recognise it. Every value is valid and ordinary: no attacks, no huge texts and no wrong types go to a tool that writes.

**What vetto may touch.** It updates or deletes an item only when a create call of the same run returned its id, and when it is clear that the id belongs to the new item:

- The id has the name of the thing: `note_id`, or an `id` inside `"note": {...}`.
- Or the id stands next to the text that vetto wrote: `{"id": 7, "title": "vetto-test-..."}`, in the answer of the create call, of the get tool, or in an entry of the list.

A bare `{"id": 7}` is not enough. It may be the number of an event or a job, and a note of yours may have the same number. So vetto looks with the get tool or in the list first, before an update too.

Every argument that points at something has to point at such an item. If one does not, the call is not made. So these never go out:

- an id that vetto did not get from its own create call, or an empty one, or `*`, `all`, `0` and `/`;
- `delete_note(id, folder_id)` or `move_note(id, to)`, because the folder is not vetto's;
- a delete without an id, or with a filter, a pattern or `recursive: true`.

**What stays SKIPPED.** vetto can only go by names and descriptions:

- tools that act on more than one item (`delete_all_notes`, `purge`, `bulk_update`);
- tools that reach people, cost money or start something (`send_email`, `invite`, `pay`, `publish`, `deploy`, `run_command`);
- tools whose name does not say that they create, update or delete one item, and tools whose description says that they send, charge, publish or delete everything. If you know better, name the tool in a scenario (below). For the first two groups that changes nothing.

**At the end** vetto deletes its items with the server's own delete tool and looks whether they are gone. It does this also after Ctrl+C, after a time limit and after a crash of the server. Then it says what it saw:

```
vetto made 3 test items: 1 deleted and gone, 1 still there, 1 not checked.
Please look for these, and delete what is still there:
  task 7, named vetto-test-5ac6c1-02: still there. delete_task refused: not allowed
  task, named vetto-test-5ac6c1-04: not checked. create_task: it answered with the id 37, and nothing showed that this is the new item
```

"Gone" means that the get tool showed the item before and does not show it any more, or that the list showed it and leaves it out after the delete. An item that was never in the list is not called gone because it is missing there.

**These servers keep a test item**, and vetto names it. Look for the name, not for the number:

- Create returns no id at all.
- Create returns only a bare id, or a sentence with an id, and nothing can confirm it: there is no get tool, and the list is missing, shows only a part, is plain text, or does not show both the id and the name.
- There is no delete tool, or it refused.

If vetto itself is killed (`kill`, a closed terminal, a power cut), nothing is cleaned: search for `vetto-test` in the account.

If a create tool needs something that must exist, such as a folder, give it under `examples:`. vetto uses it only for creating:

```yaml
examples:
  create_note: {folder_id: 12, title: "vetto-test"}   # vetto-test becomes the name for this run
```

A value from `--example` or `values:` never reaches a tool that may write.

## A CI job: `--sandbox ci-ephemeral`

vetto then calls every tool, also with wrong and hostile input. So it checks that it really runs in a CI job (GitHub Actions, GitLab, CircleCI, Azure Pipelines, Buildkite, Travis, Jenkins, Bitbucket). It stops anywhere else, on a self-hosted GitHub runner, and for a server at an address that is not the job's own machine.

## `reset:`: a command that brings the test data back

```yaml
safety:
  sandbox: account
  reset: python reset_test_data.py
```

vetto runs it after each scenario, with the environment of the server and for 60 seconds at most. If it fails, vetto calls no more tools that write and says why. The command is shown before anything runs. If vetto found the `vetto.yaml` by itself and nobody can be asked, it needs `--yes`, or the file named with `-c`.

## Scenarios: does what I wrote come back?

A single call cannot show that `delete_note` deletes. A scenario can: vetto creates a note, reads it, updates it, reads it again, looks for it in the list, deletes it and looks whether it is gone.

`vetto init` drafts scenarios from the names and schemas of your tools, as comments. They do nothing until you take the `# ` away:

```yaml
scenarios:
  - item: "note"
    create: "create_note"
    get: "get_note"
    update: "update_note"
    delete: "delete_note"
    list: "list_notes"
    holds:
      - comes back        # what create was given is what get shows
      - update is kept    # get shows what the update changed, and the rest is as it was
      - is listed         # the list shows the new item
      - every page once   # page by page the list shows each item once. vetto makes three
      - is gone           # after delete, the item is refused, missing or marked as deleted
```

**Read each line before you accept it.** What stands under `holds:` is a rule, and a server that breaks it gets a **fail**. Leave out what is not true for your server. If a deleted note can still be read and nothing in it says so, leave out `is gone`.

A scenario needs `--sandbox account`, or one of the other two ways. On a test account vetto also plays the drafts you did not accept. Those only show whether each tool answers valid input without a crash. They never judge a relation.

What vetto does not call a fail:

- **A change that shows up late.** vetto asks again for up to 5 seconds, and the report says how long it took.
- **Another way to write the same value**: trimmed, another case, `1.0` for `1`, `$10.00` for `10`, more fields, another order. A date is not compared, because servers write one moment in many ways. Neither is a password.
- **A field the answer does not show.** vetto compares only fields it sent, and only those the server shows. A field that was there before an update and is missing afterwards counts as lost.
- **A list that may be cut.** If there is no way to ask for the next page, a missing item proves nothing.
- **A step that refused.** Then the relation is SKIPPED, with the answer of the server.

A broken relation is played once more, with new items in a fresh server process. Only when it breaks again is it a fail. The finding names the step, what was expected and what came back. Its `vetto replay` command plays the steps up to that point, so it leaves one item behind.

## `expect:`: calls with a known answer

```yaml
expect:
  - tool: add
    arguments: {a: 2, b: 3}
    exact: 5
  - tool: get_weather
    arguments: {city: "Cairo"}
    contains: {city: "Cairo"}      # a mapping names fields of the answer
    regex: {time: "^\\d{4}-"}
  - tool: list_units
    schema: {type: array, minItems: 3}
```

`exact`, `contains`, `regex` and `schema` can stand together, and all of them have to hold. If one does not, twice, it is a **fail**. A tool that may write is called for `expect:` only with `ci-ephemeral` or the `--allow-*` flags, not on a test account.
