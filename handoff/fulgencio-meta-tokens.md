# Handoff: Fulgencio Meta (Facebook/Instagram) tokens

Last updated: 2026-12-04

## Goal
Meta credentials in Fulgencio's AMP config that stay valid long-term and survive restarts.

## Done
- `clubn_bot/social_networks.py`: `Router.ensure_meta_token()`.
  - *Meta Page Token* in AMP may be a user token (short- or long-lived) or a Page token.
  - With *Meta App ID* + *Meta App Secret*: short-lived user token -> `fb_exchange_token` (long-lived user
    token, ~60 days) -> `GET /<page id>?fields=access_token` -> Page token with no expiry date.
  - Page token + long-lived user token are stored in SQLite `social_kv` (`meta_page_token`, `meta_user_token`,
    `meta_src` = hash of the AMP value they came from). A new value pasted in AMP always wins.
  - Runs at start and daily from `Social.loop()`; also on `/redes-estado`, which shows a "Meta:" line.
  - Warns (log + `/redes-estado`) when the token is dead, or is an expiring Page token and no app secret is set.
- New AMP fields *Meta App ID* (`META_APP_ID`) and *Meta App Secret* (`META_APP_SECRET`, password, kept from
  Ollama via `NO_SECRETS`). Generated with `tools/gen_amp_settings.py`.
- 2026-12-04 (Theodore's ask): when a network fails in a way a person must fix (not connected, expired or
  invalid token, wrong password, no credit), the bot posts a second message with an easy numbered guide in
  Spanish (`clubn_bot/social_help.py`, `needs_human()` decides). Also after the daily Meta check when it
  warns, and on demand with `/redes-ayuda <red>`. Content problems (too long, no picture) get no guide.
- README "Facebook Page and Instagram" steps updated. Tests in `tests/test_social.py` (136 pass).

- 2026-12-06: Theodore still had to re-paste the token daily (a person's token without App ID/Secret in the
  instance gives a Page token that expires). Fix: `ensure_meta_token()` accepts a **System User** token
  (Business settings, expiration Never; no exchange needed) and derives the Page token from it; any token with
  an expiry date now gives a ⚠️ status, so the daily check posts the warning + guide until it's replaced. The
  Meta guide (`social_help.py`, `/redes-ayuda`) now walks through creating the System User token.

- 2026-12-06: Facebook posted with the new token; Instagram failed "The aspect ratio is not supported" (626x238
  PNG banner). `clubn_bot/social_images.py` now fits any picture to an Instagram JPEG (4:5..1.91:1, blurred
  background, nothing cropped), uploads it to WP media once (cached in social_kv `igimg:*`). Logs now show
  Meta's real error text. Needs Pillow (requirements.txt).

## Pending
- Merge the PR (Theodore), then Update + restart FulgenBot in AMP.
- The running instance won't show the new fields after Update: copy `clubn-ai-botconfig.json` over the
  instance's `configmanifest.json` and the `App.EnvironmentVariables` line of `clubn-ai-bot.kvp` into its
  `GenericModule.kvp` (instance stopped), as done on 2026-11-26.
- Theodore fills *Meta App ID*, *Meta App Secret* and a fresh user token in *Meta Page Token* (never in chat
  or commits), restarts, then `/redes-estado` should say "token de Página ... no caduca".

## Limits
- A Page token with no expiry still dies if the admin changes their Facebook password, loses the Page role or
  removes the app. Then paste a new user token in AMP. The bot can't renew that without a person.
- Most robust alternative if this keeps breaking: a Business Manager system-user token (doesn't depend on a
  person's login).
