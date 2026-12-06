# Setting up the Jira service accounts and credentials

This guide walks you through creating the two Atlassian **service accounts** the tool uses, giving each an **API token**, and putting those credentials in `.env.admin` and `.env.writer`.

| Account | Purpose | Credentials file | Used by |
|---|---|---|---|
| **Interim-Site-Admin** | Setup and management: creates missing custom fields, contexts and screen placements | `.env.admin` | The **Setup** page (plan and apply) and the **Self-check** page's read-only admin check |
| **Story-Writer-Bot** | Day-to-day work: creates epics and stories | `.env.writer` | The **Epics**, **Stories**, **Field check** and team-managed checklist (on **Setup**) pages |

Two accounts keep the powerful credential separate from the everyday one. The admin account is switched on only for setup and management. If the writer's token ever leaks, it can create and edit issues (and, because Atlassian's description of the `write:jira-work` scope includes deleting issues, possibly delete them) in every space the account can edit, not only the target space; it cannot change your site's configuration.

**The admin account is optional.** You only need it if you want the Setup page to create the custom fields for you. Without it, create the fields by hand in Jira (the Field check page lists exactly which ones are missing) and use only the writer account.

---

## Before you start

- **You must be an Atlassian organization admin.** Only an organization admin can create service accounts.
- **Plan limit:** each organization can have up to five service accounts for free. More requires Atlassian Guard. Service accounts do not count toward your Jira user limit.
- **Company-managed and team-managed projects are both supported, but set up differently.** The tool reads each project's style from Jira (`"style": "classic"` is company-managed, `"next-gen"` is team-managed). The **Setup** page creates fields, contexts and screen placements for company-managed projects only. For a team-managed project, a person adds the fields to each issue type's layout; see the [team-managed guide](/help/team-managed). If Jira ever refuses the writer the project read, you can write `"style": "classic"` or `"style": "next-gen"` on that project in `config.json`.
- **Service accounts cannot log in to the Atlassian web UI.** That is expected. They exist only to authenticate scripts.
- **Credentials file names** are `.env.admin` and `.env.writer`. Both are already excluded from git by `.gitignore` (`.env.*`). Never commit them.

---

## Step 1: Find your site's cloud ID

Every API call from the tool goes through Atlassian's API gateway, `https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/...`. API tokens for service accounts only work through that gateway, not on your `https://your-site.atlassian.net` address. So the tool needs your site's **cloud ID**.

Easiest way: open this in a browser, replacing the site name:

```
https://your-site.atlassian.net/_edge/tenant_info
```

The page returns a small JSON document. Copy the value of `cloudId`. It looks like `1a11d016-8984-4c3e-b9ab-142dd06acb1b`.

Atlassian's docs also describe finding it in the `admin.atlassian.com` URL after `/s/`.

> **Do not use your organization ID.** The `admin.atlassian.com/o/<id>/...` address you use to manage service accounts contains your *organization* ID. It is a different value, and using it gives `404 Not Found` errors.

Both service accounts use the **same** cloud ID.

---

## Step 2: Create the two service accounts

Do this once for each account.

1. Go to <https://admin.atlassian.com> and select your organization if you have more than one.
2. Select **Directory**, then **Service accounts**.
3. Select **Create a service account**.
4. Enter a **name** (6 to 30 characters). Use `Interim Site Admin` for the first and `Story-Writer-Bot` for the second. Atlassian's docs describe the name as alphanumeric, so if the form rejects a hyphen or space, simplify it.
5. Optionally add a **description** such as "Setup and field management for the work item tool".
6. Under the app roles, give the account access to **Jira**. Choose the ordinary access role. Do not tick admin roles here. The admin account gets its administrator powers in Step 3, so they are easy to remove later.
7. Select **Create**.

Atlassian generates the account's **email address** ending in `@serviceaccount.atlassian.com`. You cannot change it afterwards. Open each account's page and copy its email. You need it for the `.env` files.

---

## Step 3: Give each account the right Jira access

An API token can never do more than the account behind it. Service accounts are subject to the same permission rules as normal users.

### Interim-Site-Admin: site administrator access

Creating fields, contexts and screen placements needs Jira's global **Administer Jira** permission. **Only do this if you want the Setup page to create fields for you**, and only for as long as Setup is running. Grant it by adding the account to your site's Jira administrators group (named like `jira-admins-your-site`):

- From the service account: select the **more actions (•••)** menu, then **Add to group**, or
- From the group's page, select **Add members** and choose the service account.

Menu names vary slightly by Atlassian plan and by which user-management experience you have. Group changes can take a few minutes to take effect.

### Story-Writer-Bot: project access only

The writer needs permission to work inside the project, not site administration. It needs, on each project it writes to:

- **Browse Projects**
- **Create Issues**
- **Edit Issues**
- **Assign Issues**, only if the writer sets assignees

The simplest way is to add the account to the project with an ordinary role, such as **Member**, rather than **Administrator**. Then check the permission scheme actually grants those permissions to that role.

To check: in the Jira project, go to **Space settings → Permissions → Permission Helper**, enter the service account's email and an issue key, and Jira tells you what the account can do.

Do **not** add the writer to the administrators group.

---

## Step 4: Create an API token for each account

Atlassian's service-account API tokens carry **scopes**. A scope limits what the token can do. You choose the scopes when you create the token, and **you cannot change them afterwards**. To change scopes, create a new token.

For each service account:

1. Go to **admin.atlassian.com → Directory → Service accounts**.
2. Select the service account.
3. Select **Create credentials**.
4. Select **API token**, then **Next**. (The other option, an OAuth 2.0 credential, is a client ID and secret. This guide uses API tokens.)
5. Give the token a **name** that says what it is for (for example `field-setup-tool`). Choose an **expiry**. The allowed range is 1 to 365 days, and the default is one year. Select **Next**.
6. **Select scopes** (see the table below). If the scope picker is long, filter by the scope name. Select **Next**.
7. Review, then select **Create**.
8. Select **Copy to clipboard** and paste the token into your password manager immediately.

> **You cannot see the token again after this step.** If you lose it, create a new one.

### Scopes to select

Select only what each account needs.

**Interim-Site-Admin** (the setup token):

| Scope | Why |
|---|---|
| `read:jira-work` | Read projects, issue types, fields, create metadata |
| `manage:jira-configuration` | Create custom fields, field contexts, and read issue-type screen schemes |
| `manage:jira-project` | Read screen schemes, screens and screen tabs, and add fields to screens |
| `read:jira-user` | Optional. Only fills in the "Authenticated as" line at startup |

**Story-Writer-Bot** (the day-to-day token):

| Scope | Why |
|---|---|
| `read:jira-work` | Read projects and create metadata |
| `read:project:jira` | Read the project itself, including whether it is company-managed or team-managed |
| `write:jira-work` | Create and edit issues, set field values and parent links |
| `read:jira-user` | Optional. Only fills in the "Authenticated as" line, or if the writer must look up users |
| `write:attachment:jira` | Optional, and **not used by the app today**. Reserved for a planned feature: attaching the source YAML of an Epic or Story to its Jira issue. `write:jira-work` may already cover adding attachments, which would make this scope redundant: Atlassian's scope list describes `write:jira-work` as "Create and edit issues in Jira, post comments as the user, create worklogs, and delete issues" and does not itemise attachments ([scopes](https://developer.atlassian.com/cloud/jira/platform/scopes-for-oauth-2-3LO-and-forge-apps/)); adding an attachment also needs the project permissions Browse Projects and Create attachments ([Atlassian](https://support.atlassian.com/jira/kb/how-to-add-an-attachment-to-a-jira-cloud-issue-using-rest-api/)). Use only the scopes the app uses today, unless the attachment feature is being built. |

The writer does **not** need `manage:jira-configuration` or `manage:jira-project`. Leaving them off is deliberate.

If a call fails with `401 ... scope does not match`, the token is missing a scope for that endpoint. Create a new token with the extra scope, put it in the `.env` file, and revoke the old one.

---

## Step 5: Fill in `.env.admin` and `.env.writer`

Start from the example file. `install.bat` already creates `.env.writer` from it the first time it runs. To make the admin file too (optional, see above), in a Windows terminal in the tool's folder:

```
copy .env.example .env.admin
copy .env.example .env.writer
```

(Skip the second line if `.env.writer` already exists.) Edit each file so it contains these three lines, using that account's own values:

**`.env.admin`**

```
JIRA_EMAIL=interim-site-admin-xxxxxxxxxx@serviceaccount.atlassian.com
JIRA_API_TOKEN=paste-the-admin-token-here
JIRA_CLOUD_ID=paste-your-cloud-id-here
```

**`.env.writer`**

```
JIRA_EMAIL=story-writer-bot-xxxxxxxxxx@serviceaccount.atlassian.com
JIRA_API_TOKEN=paste-the-writer-token-here
JIRA_CLOUD_ID=paste-your-cloud-id-here
```

Rules that avoid the usual problems:

- **Use each account's own email and token.** The email must be the service account's `@serviceaccount.atlassian.com` address, and the token must be the one created for that same account. Mixing them gives `401` errors.
- **No spaces around `=`.** Write `JIRA_EMAIL=bot@...`, not `JIRA_EMAIL = bot@...`.
- **No quotes needed.** Add quotes only if a value contains a space or a `#`.
- **Remove or comment out any `JIRA_CLIENT_ID` and `JIRA_CLIENT_SECRET` lines.** This app does not use OAuth: it always uses the API token, and it warns you if those lines are present.
- **`JIRA_BASE_URL` is not needed** when `JIRA_CLOUD_ID` is set.
- **Save as plain UTF-8 without a BOM.** VS Code's default is fine. Notepad's "UTF-8 with BOM" can make the first line unreadable, and the tool reports `JIRA_EMAIL` as missing even though it is visibly there.
- **Never commit these files or paste the tokens into chat, email or tickets.**

How authentication works: the tool sends the service account's email and token using HTTP Basic authentication (email as the username, token as the password) to `https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/...`. Atlassian's docs say Bearer authentication also works with these tokens. The tool uses Basic.

---

## Step 6: Verify the credentials

1. Run `install.bat` once. It creates the Python environment, installs the packages, and creates `.env.writer` and `config.json` from their examples if they do not exist. Then run `start.bat` and open the app.
2. In `config.json`, replace `YOURPROJECTKEY` with your project key (and set `site` to your Jira address, so the app can link to issues).
3. Open the **Self-check** page. It runs these checks:

| Check | What it tells you | Needs |
|---|---|---|
| **Installation** | Python and packages are present, `config.json`, `field_map.json` and the credential files are complete and valid | Nothing; runs offline |
| **Writer account** | The writer can sign in, and **every configured field is ready for it to create issues** (this is the check that matters day to day) | `.env.writer` |
| **Admin account** (optional) | The admin can sign in, whether it is in the administrators group right now, and how many items Setup could add | `.env.admin` |

A working account shows a line like `Authenticated as: Story-Writer-Bot (app)`. If you see `Authenticated as: unknown`, only the optional `read:jira-user` scope is missing, and nothing else is affected. The writer's check ends with every configured field ready. Refused calls for contexts and screens are expected for the writer, because it is not an administrator.

To create any missing fields, open the **Setup** page (see "Setup" below), then run the Self-check again.

## Starting and stopping the app

- **Start:** run `start.bat`. It opens your browser at `http://127.0.0.1:5000/` (the port is `PORT` in `.env.writer`, if you set one). The app listens on this computer only.
- **Stop:** press **Ctrl+C** in its window, or close the window. Either stops the app; the pages then say "Could not reach the app". Starting it again works straight away.
- **Optional check that it has really stopped:** in PowerShell, `Get-NetTCPConnection -LocalPort 5000` (use your own port if you set `PORT`). It should print nothing.
- **A page left open from an earlier run** shows "This page is from an earlier session of the app. Reload it." with a **Reload** button. That is on purpose: each run hands its own pages a new token, and only those pages may use the app. Press Reload.

---

## Setup (optional): let the app create the fields

1. In Jira, add Interim-Site-Admin to the administrators group (Step 3).
2. Open the **Setup** page. It reads Jira and lists what is missing. Nothing is ticked for you.
3. Tick what you want and apply. Fields (and contexts) first, then screens. A screen shared with other issue types is flagged before anything is added. Setup only adds; it never deletes or renames anything. It may need more than one round, because screens depend on the fields existing.
4. When Setup says everything is in place and the writer's check passes, **remove Interim-Site-Admin from the administrators group.**

---

## Before the first real run

Do this once, in this order, the first time the app is pointed at a real site (not a test space). Each step is a check as well as an instruction.

1. **Start from a clean local state.** The app remembers what it created in `workitems.db` (which proposed key became which Jira key). A database left from test runs would make the real run believe Epics already exist, and refuse to create them. So, with the app stopped (see above), **move these out of the app's folder**:
   - `workitems.db` (and `workitems.db-journal`, `workitems.db-wal` and `workitems.db-shm` if they exist);
   - the exported files in the `output` folder (they hold keys from the test project);
   - `field_ids.json` and `field_ids.report.json` (the Field check rebuilds them).

   Move them to a folder that is **not in Git and not a synced folder** (they hold full Epic and Story text, unencrypted). The app creates a fresh, empty `workitems.db` the next time it starts. Do not use "forget this mapping" for this: it is for an issue someone deleted in Jira, one at a time, and is not a reset.
2. **The writer service account exists on the real site** (Steps 2 to 5 above), and its API token's scopes include `read:jira-work`, `write:jira-work` and `read:project:jira` (and, optionally, `read:jira-user`). `write:attachment:jira` is optional and unused today: use only the scopes the app uses unless the attachment feature is being built (see the scope table above).
3. **The writer is allowed to create and edit in the target space.** Open the space's **Access** setting in Jira and check what the writer account can do there.
   - **What we observed on DROP:** the space's Access setting is **"Everyone's an admin"** (anyone with access to the site can access and administer the space). The writer account is **not listed in the space's People**; a service account cannot be added from the People page. It works because of that site-wide access.
   - **Do not copy this to a real space.** Check what the writer can do there (create and edit, and nothing it does not need), for example by running the Field check and creating one test Epic.
   - **The Access options** are: **Everyone's an admin** (anyone with access to the site can access and administer the space); **Private** (only admins and people you add); **Limited** (anyone on the site can view and comment; only people you add can create and edit); **Open** (anyone with access to the site can search, view, create and edit). **Limited** and **Private** need the writer to be added, which may not be possible for a service account. **Open** looks like the least privilege that works, but this has not been tested.
4. **Add the seven fields to the Epic and Story layouts** as the [team-managed guide](/help/team-managed) describes: both issue types, each saved.
5. **Use a `config.json` that lists only the target project**, with `site` set to the real Jira address. Remove every other project from it, so that no create or edit can land in another project.
6. **Run the checks.** Open the **Field check** and the **Self-check**: every field must be create-ready for the target project, and the writer must sign in. On the **Setup** page, the team-managed checklist must show **yes** everywhere.
7. **Back up `workitems.db`** (next section) before the first create.

---

## Back up `workitems.db` before each real session

`workitems.db` is the **only record** of which proposed key became which Jira key. The app cannot rebuild it by looking at Jira (adopting Stories that already exist is not built), so a lost database means a lost key map.

- **When:** before each real session, with the app stopped.
- **How:** copy the file (and `workitems.db-wal` and `workitems.db-shm` if they exist) to a folder that is **not in Git and not synced**, with the date in the name, for example `workitems.db.2026-10-05`.
- **Restore:** stop the app, put the copy back as `workitems.db`, and start the app.
- **Keep it private:** the file and every copy hold the full Epic and Story text, unencrypted.

---

## Day-to-day care

- **Back up `workitems.db` before each real session** (see above), and keep the copy out of Git and out of synced folders.
- **Remove admin access when you are done.** Take Interim-Site-Admin out of the Jira administrators group after setup. Add it back only when you need to change the configuration.
- **Rotate before expiry.** Tokens expire (maximum 365 days). Put a reminder in your calendar. To rotate: create a new token on the same service account, update the `.env` file, confirm the Self-check passes, then revoke the old token.
- **To revoke a token:** admin.atlassian.com → **Directory → Service accounts** → the account → **Credentials → Revoke**. Revocation can take up to 10 minutes.
- **See which tokens exist:** on the service accounts list, use **more actions (•••) → View API tokens** to see creation dates, expiry dates and when each was last used.
- **If a token leaks:** revoke it immediately and create a new one.

---

## Troubleshooting

| What you see | Likely cause | What to do |
|---|---|---|
| `Credentials file not found: .env.writer` (or `.env.admin`) | File missing or misnamed | Check the name and location. The app reads these files from its own folder |
| `Missing from .env.writer: JIRA_EMAIL` (but it is there) | A typo in the key, or a stray character before it | Check the spelling and that there are no spaces around `=`. (A BOM at the start of the file is tolerated) |
| `Jira refused the request: GET /field -> 401` | Wrong email or token, token expired or revoked, or mismatched account | Check the email and token pair. Create a new token if unsure |
| `404 Not Found` on the first calls | Cloud ID is wrong, often the organization ID | Redo Step 1 and use the `cloudId` from `_edge/tenant_info` |
| `Authenticated as: unknown (GET /myself -> 401)` | Token lacks `read:jira-user` | Harmless. Ignore it, or use a new token that includes it |
| `401 Unauthorized; scope does not match` in the refused-calls list | The token lacks a scope for that endpoint | Create a new token with the missing scope. Scopes cannot be edited |
| `403 Only Jira administrators can ...`, or Setup says the account is "not a Jira administrator right now" | The admin account is not in the administrators group | Add the admin account to the administrators group (Step 3), wait a few minutes, and press **Read Jira again** |
| `cannot read project (... 404 ...)` and a list of projects | Wrong project key, or the account cannot see that project | Compare the key with the list printed. Add the account to the project |
| `FAILED: field:...` on the Setup page with a 403 | Admin token or permission is incomplete | Check the admin account's group and scopes |
| Setup succeeded, but the writer's check fails | The writer lacks a project permission, such as Create Issues, or the field is not on the create screen | Use the Permission Helper (Step 3) for the writer, and check the Setup page has nothing left to add |
| A field Setup just created is reported as missing | Jira's plain field list is cached and can lag behind a new field (in our run it listed the fields once they were on screens) | Finish Setup (screens), then check again. Setup itself looks fields up by name from two sources, so it will not create duplicates |
| A field you renamed in Jira is reported as missing | Field names must match `config.json` exactly: no case changes, no extra spaces or prefixes | Rename it back, or change the name in `config.json` |
| Fields appear on issue types you did not intend | New fields get a global context, and screens can be shared | See the tool's notes on field schemes and "Available on" in the space's Fields settings |

---

## Reference

- Atlassian: [Understand service accounts](https://support.atlassian.com/user-management/docs/understand-service-accounts/)
- Atlassian: [Manage API tokens for service accounts](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/)
- Atlassian: [Jira scopes for OAuth 2.0 and Forge apps](https://developer.atlassian.com/cloud/jira/platform/scopes-for-oauth-2-3LO-and-forge-apps/)
