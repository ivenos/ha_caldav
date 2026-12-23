# Configuration

The [README](../README.md#configuration) lists all options. This page describes the details.

## Connection

- A server without TLS needs `http://` in front of its address. The password is then sent unencrypted.
- A CA bundle, a client certificate and its key can be set under **Certificates**.
- Once the server refuses the password, the account stops asking the server until you enter the new password.
- A calendar that is both shared with you and delegated to you is listed twice, and its reminders fire for both. Untick one of the two.
- When you change the connection, calendars the new server doesn't have are removed from the selection and lose their own settings. If no selected calendar is left, all calendars are included again.

## Options per calendar

Days ahead, Include all-day events, Only busy events and Read-only can also be set for a single calendar. A to-do list or a journal without events only has Read-only.

Only busy events applies to the state, the calendar view, automations and reminders.

## Renaming calendars

- Renaming a calendar or to-do list in Home Assistant renames it on the server, and its other entities follow.
- If the account isn't loaded, the server gets the new name as soon as it is.
- The name of a read-only calendar stays in Home Assistant.
