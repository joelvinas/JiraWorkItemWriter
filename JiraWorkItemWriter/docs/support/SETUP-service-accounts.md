# Setting up the Jira service accounts and credentials

This guide walks you through creating the two Atlassian **service accounts** the tool uses, giving each an **API token**, and putting those credentials in `.env.admin` and `.env.writer`.

| Account | Purpose | Credentials file | Runs |
|---|---|---|---|
| **Interim-Site-Admin** | Setup and management: creates missing custom fields, contexts and screen placements | `.env.admin` | `Test_1.bat`, `Test_2.bat` |
| **Story-Writer-Bot** | Day-to-day work: creates epics and stories | `.env.writer` | `Test_3.bat`, the writer script |

Two accounts keep the powerful credential separate from the everyday one. The admin account is switched on only for setup and management. If the writer's token ever leaks, it can create issues but cannot change your site's configuration.

---

## Before you start

- **You must be an Atlassian organization admin.** Only an organization admin can create service accounts.
- **Plan limit:** each organization can have up to five service accounts for free. More requires Atlassian Guard. Service accounts do not count toward your Jira user limit.
- **The Jira project must be company-managed.** The tool refuses team-managed projects. In the Jira UI, space settings for a company-managed project show screens, field schemes and workflows. In the API, `"style": "classic"` means company-managed.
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

Creating fields, contexts and screen placements needs Jira's global **Administer Jira** permission. Grant it by adding the account to your site's Jira administrators group (named like `jira-admins-your-site`):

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
| `write:jira-work` | Create and edit issues, set field values and parent links |
| `read:jira-user` | Optional. Only fills in the "Authenticated as" line, or if the writer must look up users |

The writer does **not** need `manage:jira-configuration` or `manage:jira-project`. Leaving them off is deliberate.

If a call fails with `401 ... scope does not match`, the token is missing a scope for that endpoint. Create a new token with the extra scope, put it in the `.env` file, and revoke the old one.

---

## Step 5: Fill in `.env.admin` and `.env.writer`

Start from the example file, once for each account. In a Windows terminal in the tool's folder:

```
copy .env.example .env.admin
copy .env.example .env.writer
```

Edit each file so it contains exactly these three lines, using that account's own values:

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
- **Remove or comment out the example's other options.** If `JIRA_CLIENT_ID` and `JIRA_CLIENT_SECRET` are present, the tool uses OAuth instead and ignores the token. If it prints a note saying `JIRA_API_TOKEN` is being ignored, that is why.
- **`JIRA_BASE_URL` is not needed** when `JIRA_CLOUD_ID` is set.
- **Save as plain UTF-8 without a BOM.** VS Code's default is fine. Notepad's "UTF-8 with BOM" can make the first line unreadable, and the tool reports `JIRA_EMAIL` as missing even though it is visibly there.
- **Never commit these files or paste the tokens into chat, email or tickets.**

How authentication works: the tool sends the service account's email and token using HTTP Basic authentication (email as the username, token as the password) to `https://api.atlassian.com/ex/jira/{cloudId}/rest/api/3/...`. Atlassian's docs say Bearer authentication also works with these tokens. The tool uses Basic.

---

## Step 6: Verify the credentials

1. Make sure the Python environment is installed (`install.bat`).
2. In `config.json`, set `projects` to your project key.
3. Double-click `Test_1.bat`. It runs read-only as the admin account.

A working setup starts with two lines like these:

```
Auth: API token via api.atlassian.com gateway, as interim-site-admin-xxxxxxxxxx@serviceaccount.atlassian.com
Authenticated as: Interim Site Admin (app)
```

Check that the email on the first line is the one you intended. If you see `Authenticated as: unknown`, only the optional `read:jira-user` scope is missing, and nothing else is affected.

A fully working admin run ends with no "Calls Jira refused" section.

Run order:

1. `Test_1.bat` (admin, read-only)
2. `Test_2.bat` (admin, creates missing fields and asks about each screen change)
3. `Test_3.bat` (writer, read-only). An exit code of **0** means the writer can create issues with every configured field. Refused calls for contexts and screens are expected here, because the writer is not an administrator.

---

## Day-to-day care

- **Remove admin access when you are done.** Take Interim-Site-Admin out of the Jira administrators group after setup. Add it back only when you need to change the configuration.
- **Rotate before expiry.** Tokens expire (maximum 365 days). Put a reminder in your calendar. To rotate: create a new token on the same service account, update the `.env` file, confirm the tests pass, then revoke the old token.
- **To revoke a token:** admin.atlassian.com → **Directory → Service accounts** → the account → **Credentials → Revoke**. Revocation can take up to 10 minutes.
- **See which tokens exist:** on the service accounts list, use **more actions (•••) → View API tokens** to see creation dates, expiry dates and when each was last used.
- **If a token leaks:** revoke it immediately and create a new one.

---

## Troubleshooting

| What you see | Likely cause | What to do |
|---|---|---|
| `Credentials file not found: .env.admin` | File missing, misnamed, or the script ran from another folder | Check the name and location. The `.bat` files switch to their own folder |
| `Missing from .env: JIRA_EMAIL` (but it is there) | File saved with a BOM, or a typo in the key | Re-save as UTF-8 without BOM; check the spelling |
| `Jira rejected a request: GET /field -> 401` | Wrong email or token, token expired or revoked, or mismatched account | Check the email and token pair. Create a new token if unsure |
| `404 Not Found` on the first calls | Cloud ID is wrong, often the organization ID | Redo Step 1 and use the `cloudId` from `_edge/tenant_info` |
| `Authenticated as: unknown (GET /myself -> 401)` | Token lacks `read:jira-user` | Harmless. Ignore it, or use a new token that includes it |
| `401 Unauthorized; scope does not match` in the refused-calls list | The token lacks a scope for that endpoint | Create a new token with the missing scope. Scopes cannot be edited |
| `403 Only Jira administrators can ...` | The account is not a Jira administrator | Add the admin account to the administrators group (Step 3) and wait a few minutes |
| `cannot read project (... 404 ...)` and a list of projects | Wrong project key, or the account cannot see that project | Compare the key with the list printed. Add the account to the project |
| `create_failed 403` for a field | Admin token or permission is incomplete | Check the admin account's group and scopes |
| `Test_3` fails but `Test_2` passed | The writer lacks a project permission, such as Create Issues | Use the Permission Helper (Step 3) for the writer |
| Fields appear on issue types you did not intend | New fields get a global context, and screens can be shared | See the tool's notes on field schemes and "Available on" in the space's Fields settings |

---

## Reference

- Atlassian: [Understand service accounts](https://support.atlassian.com/user-management/docs/understand-service-accounts/)
- Atlassian: [Manage API tokens for service accounts](https://support.atlassian.com/user-management/docs/manage-api-tokens-for-service-accounts/)
- Atlassian: [Jira scopes for OAuth 2.0 and Forge apps](https://developer.atlassian.com/cloud/jira/platform/scopes-for-oauth-2-3LO-and-forge-apps/)
