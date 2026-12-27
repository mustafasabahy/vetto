# Servers that want a login

Many servers at an address let you in only after a login in the browser (OAuth). When vetto meets one and you sit at a terminal, it asks. This is not in 0.3.0.

```text
vetto could not connect. The server wants you to log in (HTTP 401).
Log in on its login page, in your browser? vetto sees no password. No: type a token [Y/n]:
```

With yes, your browser opens the login page that the server names. You log in there, and vetto goes on by itself. It works with `vetto scan`, `call`, `replay`, `plan`, `lock`, `diff`, `pick` and `try`.

- vetto sees no password. It gets a token, keeps it in memory, sends it to this server only, and hides it in everything it prints. When vetto ends, the token is gone from this computer. The company may still list "vetto" among the apps you let in: you can remove it there.
- vetto prints the address of the login page before it opens it. Read it: it should belong to the company you know. vetto opens no page without `https://`, except on this computer.
- vetto now acts as you. Use a test account, not the one with your real data.
- A token often ends after an hour. A scan that takes longer can then stop with "wants you to log in".

## In CI

Nobody is there to log in. Get a token from the company, keep it as a secret, and pass it on:

```bash
vetto scan https://api.example.com/mcp --header "Authorization: Bearer $TOKEN"
```

## When it does not work

- **"does not let new programs sign up"**: the company has to know each program before. Get a token on its web site and answer no, then paste it.
- **"did not name a login page"**: the server says no, and not where to log in. Its own page may say how to get a token.

vetto does not test the login itself, such as whether an old token is refused. It only looks at where a client can find the login page.
