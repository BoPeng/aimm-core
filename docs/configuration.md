# Configuration, accounts, users and email

## Configuration files and accounts

- `~/.aimm/config.toml` is the configuration (`AIMM_HOME` sets another folder).
- `aimm run --config tom.toml` lays that file over it. The two are one configuration, of the
  **account** `tom`; without `--config` the account is `default`.
- Each account has its own database and log, `~/.aimm/tom.db` and `tom.log`, so
  `aimm run --config tom.toml` and `aimm run --config jen.toml` can run side by side.

## Users

An account notifies its users. None needs to be written: without a `[user]` section there is
one user, named after the account, who receives every email and notification section.

```toml
[user.jen]
email = "jen@example.com"

[user.bob]
telegram_chat_id = "123456"
notify_with = ["notification.telegram"]   # all sections if unset
remind = "3 days"                          # tell again if still for sale

[item.bike]
search_phrases = "road bike"
notify = ["jen"]                           # every user if unset
```

A plain `[user]` section holds the options of the account's own user. When there are
`[user.NAME]` sections, that user is added only if an item or marketplace names it in
`notify`.

## Email

aimm sends email through any SMTP server, with an `[email.<name>]` section:

```toml
[email.mail]
smtp_server = "smtp.example.com"
smtp_port = 587                       # the default; 465 for TLS from the start
smtp_username = "me@example.com"
smtp_password = "${SMTP_PASSWORD}"    # read from the environment
# digest_at = "08:00"                 # the daily digest by email

[user]
email = "me@example.com"              # or a list
```

Each alert is an HTML email with the listings and their photos, and a plain-text part. Plugins
add providers whose server and sign-in are known (below).
