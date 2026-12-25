# Actions

Called as `ha_caldav.<action>` on a calendar or to-do list, `create_calendar` and `delete_calendar` on the account.

| Action | What it does |
|---|---|
| `create_event`, `update_event`, `delete_event` | Create, change or delete an event, a single occurrence of a series or an occurrence and everything after it |
| `search_events` | Search by summary, description, location, category, status or UID, or list a time span. Returns `events`, one per occurrence within a start and end |
| `get_free_busy` | Returns the busy `periods` in a time window, and those of other people as `attendees` |
| `get_invitations`, `respond_to_invitation` | Returns the `invitations` that wait for an answer, and accepts, declines or tentatively accepts one or a single occurrence of it |
| `create_todo`, `update_todo` | Create or change a to-do or a subtask, found by its name or UID, with the fields of `todo.add_item` and `todo.update_item` |
| `search_todos` | Returns the `todos` of a list with all their properties and `parent_uid`, optionally filtered by text or status |
| `create_journal`, `update_journal`, `delete_journal` | Create, change or delete a journal entry |
| `search_journals` | Returns the `journals` of a calendar, optionally filtered by text or a start and end |
| `move_event`, `move_todo` | Move or copy an event to another calendar, or a to-do and its subtasks to another list |
| `import_ics`, `export_ics` | Import iCalendar data without sending invitations, which SOGo sends anyway, or return it as `ics` |
| `set_calendar_color` | Set the calendar color on the server |
| `share_calendar`, `unshare_calendar`, `get_calendar_shares` | Share one of the account's own calendars with another account on the server for reading or writing, stop sharing it, or return the `shares` of a calendar, administrators only |
| `create_calendar`, `delete_calendar` | Create a calendar for events, to-dos or journal entries, or delete one of the account's own, administrators only |

## To-dos

Completing, canceling or deleting a to-do does the same to its subtasks, and reopening one reopens the to-dos above it. Deleting a completed to-do leaves its open subtasks. A subtask without a position of its own is listed under its parent, after the subtasks that have one. When another app changed only the current occurrence of a recurring to-do, the list shows that occurrence, and an edit in [Home Assistant](https://www.home-assistant.io/) changes it. When it deleted or completed that occurrence, the list shows the next one. A recurring to-do with extra dates (RDATE) or an exclusion rule (EXRULE) from another app can't be completed or get another start or due date.

## Series and invitations

Attendees:

- Changing the time of an event you organize, or how it repeats, asks the attendees to answer again.
- Changing only the alarms of an event or to-do, or the order of a to-do list, sends nothing to the attendees, and neither does copying a to-do to another list.
- An event with attendees can be moved to another calendar of the same account but not copied.
- On Baikal, `get_free_busy` returns the busy times of another person only if they delegated their calendars to the account. Anyone else comes back as `null`.
- On SOGo, `get_free_busy` isn't available.
- An invitation from someone else can be changed or deleted for the whole series or one occurrence, but not from a later occurrence on. The same goes for changing only the alarms of a series with attendees.
- On SOGo, a whole series can't be answered here once one of its dates has an answer of its own. Answer the dates one by one, or the series in SOGo itself.

A series from another app:

- With extra dates (RDATE) or a change for all later dates (RANGE=THISANDFUTURE), it can only be changed or deleted as a whole. It can't be moved or given another rule.
- With an exclusion rule (EXRULE), it can't be changed from a later date on, moved or given another rule.
