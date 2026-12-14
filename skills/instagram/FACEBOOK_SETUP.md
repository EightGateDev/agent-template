# Facebook Page — setup protocol (Facebook Login)

Connects your **Facebook Business Page** — publishing, editing, deleting posts,
comments, and Messenger — and, in the same consent screen, upgrades your **Instagram**
connection to the login flow that can delete posts.

Everything happens over Telegram. The owner never opens a terminal.

## Why this exists next to the Instagram connection

`platforms/instagram.py` uses *Instagram API with Instagram Login*. That product has no
concept of a Facebook Page and — the reason this module was written — Meta exposes **no
DELETE on a media object** there. Deleting an Instagram post is documented as *"Instagram
API with Facebook login only"*, gated behind `instagram_manage_contents`.

So if you need any of the following, you need this flow:

| Need | Instagram Login | Facebook Login |
|---|---|---|
| Post to Instagram | ✅ | ✅ |
| Instagram DMs / comments | ✅ | ✅ |
| **Delete an Instagram post** | ❌ | ✅ |
| Facebook Page posts | ❌ | ✅ |
| Facebook Messenger / Page comments | ❌ | ✅ |

Once connected, `_ig_ctx()` in `platforms/instagram.py` routes Instagram calls through the
Page token automatically. Nothing else has to change.

## Hard prerequisite the owner must do themselves

**The Instagram Business account has to be linked to the Facebook Page**
(Instagram → Settings → Accounts Center → Linked accounts).

Without it Meta returns no `instagram_business_account` on the Page, `FACEBOOK_IG_USER_ID`
stays empty, and Instagram deletion silently has nothing to work with. `facebook_status`
reports this explicitly — check it before promising the owner that reposting works.

## App access

The Meta app is your own (`META_APP_ID` / `META_APP_SECRET` from https://developers.facebook.com). While it is in
**Development mode** every permission below is granted **without App Review**, but only to
people holding a role on the app (Administrator / Developer / Tester) — and only for Pages
and Instagram accounts those people administer.

So before anyone other than the app's creator can authorize anything, add them under
**App Dashboard → App roles → Roles → Add people**, and have them accept the invite at
`developers.facebook.com`. Webhook deliveries follow the same rule: in Development mode
events arrive only for role-holders' assets.

## Connect flow (what the agent runs)

```
facebook_get_auth_url            -> send the link to the owner in Telegram
# owner signs in, picks the Page, grants access, lands on a redirect URL
facebook_exchange_code "<code>"  -> binds the Page, stores tokens, subscribes webhooks
facebook_status                  -> verify: Page bound, Instagram linked, token alive
```

With several Pages on the account, `facebook_exchange_code` lists them and stops;
run `facebook_select_page <id>` with the one the owner names.

## Scopes requested

```
pages_show_list  pages_read_engagement  pages_manage_posts
pages_manage_engagement  pages_messaging
instagram_basic  instagram_content_publish  instagram_manage_comments
instagram_manage_messages  instagram_manage_contents
```

`instagram_manage_contents` is the only one that unlocks deleting an Instagram post.

## Env written

| Key | What it is |
|---|---|
| `FACEBOOK_USER_TOKEN` | long-lived user token (~60 days) |
| `FACEBOOK_PAGE_ID` / `FACEBOOK_PAGE_NAME` | the bound Page |
| `FACEBOOK_PAGE_TOKEN` | Page token — does not expire when derived from a long-lived user token |
| `FACEBOOK_IG_USER_ID` | linked Instagram Business account; empty means the link is missing |

## Limits worth knowing before promising anything

- **Facebook Groups cannot be posted to.** Meta removed the Groups API and
  `publish_to_groups` on 2024-04-22. No tool of any vendor does this any more. The honest
  workaround is to hand the owner a ready-made post they paste themselves.
- **Messenger replies only inside the 24-hour window** since the person last wrote.
  Outside it Meta rejects the send; escalate to the owner instead of retrying.
- **Instagram captions cannot be edited** by any flow. Facebook post text can
  (`facebook_edit_post`); on Instagram use `instagram_comment_on_media`.
- **Instagram publishes at most 25 posts / 24h** per account, rolling.
