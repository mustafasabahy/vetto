# Known problems in a server's packages

A server brings other people's packages along. `vetto packages` looks up whether something bad is known about them. It is not in 0.3.0.

```bash
vetto packages pypi:mcp-server-time
vetto packages npm:@modelcontextprotocol/server-everything
vetto packages ./my-server
vetto packages "uvx my-server"
vetto packages .mcp.json --server weather
```

```text
2 package(s) looked up, 2 with known problems
  minimist 1.2.0  critical · GHSA-xvch-5gv4-984h · fixed in 1.2.6
     Prototype Pollution in minimist
```

## What it does

1. It works out the list. For a package on PyPI or npm: what would be installed on this computer today (for Python: with the version of Python that vetto runs on). For a folder: `uv.lock`, else `requirements.txt`, else `pyproject.toml`, and `package-lock.json`, else `package.json`. Packages that only the developer needs are left out.
2. [pip-audit](https://pypi.org/project/pip-audit/) (Python, downloaded by `uvx`) and [npm audit](https://docs.npmjs.com/cli/commands/npm-audit) look up the names and versions. The findings are theirs, not vetto's.

Nothing is installed, no server is started and no code of the packages runs. The names and versions of all packages in the list go to pypi.org or to your npm registry, as they do when you install them.

## The exit code

| Code | Meaning |
|---|---|
| 0 | Nothing is known about any package that was looked up |
| 1 | Something is known about at least one |
| 3 | vetto cannot tell which packages the server has |
| 4 | There was no answer, for example without a network. This is never reported as 0 |

A package that is not in the database, such as one of your own, is named and does not change the code.

## What it does not say

- "Known" means that somebody wrote it down for this version. It is no proof that your server can be hurt by it.
- "Nothing known" does not mean safe. New problems, and packages made to do harm, are often in no database yet.
- With `yarn.lock` or `pnpm-lock.yaml`, vetto takes what npm would install from `package.json` today, which can be other versions than yours.
- A package that exists only as source would have to run to say what it needs. vetto does not do that, and says so.
- It cannot look into a Docker image or a server at an address.
