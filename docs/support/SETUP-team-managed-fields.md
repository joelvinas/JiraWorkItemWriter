# Adding the custom fields to a team-managed space

This guide is for **team-managed** Jira spaces (Jira calls their style `next-gen` in the API). On a company-managed project the **Setup** page creates fields and puts them on screens for you. A team-managed space has no screens or field schemes to change, so the tool never changes it: **a person adds the fields to each issue type's layout in Jira, once per space.**

The tool creates and edits only **Epics** and **Stories**. So the fields have to be on the layout of **both** the Epic and the Story issue type. Task and Bug are not managed by the tool and need nothing.

| Issue type | Fields to add |
|---|---|
| **Epic** | Phase, Document Section Reference, Relative Complexity Note |
| **Story** | Acceptance Criteria, Implementation Prompt, Technical & Architectural Guardrails, Unit & Integration Test Specifications |

The **Setup** page shows this checklist for each team-managed project in `config.json`, read live from Jira, with a **yes** or **NO** beside every field. It never needs the admin account.

---

## Before you start

- **The fields must already exist.** They are site-wide fields, created once for the whole site (the **Setup** page creates them from a company-managed project, or a Jira administrator creates them under *Settings > Issues > Custom fields*). A team-managed space reuses them: **do not create new fields inside the space**, because a space-level field with the same name is a different field, and the tool would not know which to use. Names must match `config.json` exactly, including capital letters.
- **You need to be able to change the space's settings** (a space administrator).
- **Do this once per space.** Each team-managed space has its own layouts.

---

## Step 1: Open the layout of an issue type

1. Open the space in Jira.
2. Select **Space settings** (the gear at the bottom of the left menu), then **Work items** (older sites call this **Issue types**).
3. Select the issue type, for example **Epic**. The editor shows the fields on that type's layout.

## Step 2: Add the fields

1. Select **Add fields** (or the **+** in the field list).
2. Search for each field by name. Select the fields from the table above for this issue type. The existing site-wide fields appear in the list; they show the same names as in `config.json`.
3. Select **Save changes**. **Nothing is added until you save.**

## Step 3: Repeat for the other issue type

Do Step 1 and 2 again for **Story**. A field that is on the Story layout is not on the Epic layout, and the other way round. Each type needs its own fields and its own **Save changes**.

## Step 4: Check

Open the **Setup** page (or the **Field check** page) and look at the team-managed section. Every row should say **yes**. If a row says **NO**, the Field check names it:

| What the check says | What it means | What to do |
|---|---|---|
| `'Phase' is not on the Epic layout of this team-managed project. Add it in Space settings > Work items > Epic > Add fields, then Save changes` | The field exists on the site but is not on that issue type's layout, or the change was not saved | Do Step 2 for that issue type, and select **Save changes** |
| `'Phase' is not on the Epic layout and the site's field list does not show it either` | The field is not on the layout and the tool cannot find it by that exact name anywhere | A Jira administrator has to create it first (with exactly that name and type), or the name differs from `config.json` |
| `... is on the layout with a different type than config.json expects` | A field with that name is on the layout, but it is a different field type (for example, a paragraph where a short text is expected) | Remove it from the layout and add the right one, or fix the type in `config.json` |
| `several custom fields on the layout share this name and type` | Two fields on the same layout have the same name | Remove the one that is not the site-wide field |
| `issue type 'Epic' is not in this project` | The space has no issue type with that name | Check the issue type names in the space's **Work items** settings |

If one space passes and another fails, only the failing space is affected: the others keep working.

---

## Good to know

- **Ids differ between spaces.** Issue type ids and, if a space has its own field with the same name, field ids are read from each space on its own. Nothing is copied from one space to another.
- **Editing in Jira later.** Removing a field from a layout makes the Field check fail for that type, and the tool stops using that space until it is added back.
- **The writer account** only needs its usual scopes (see the [Setup guide](/help/setup)). It reads the space's create metadata, which is what decides whether a field is ready.
- **If the project read is refused** for the writer, add `"style": "next-gen"` to that project in `config.json` and the tool will use that.
