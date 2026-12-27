# Configuration

The [README](../README.md#configuration) lists all options. This page describes the details.

## Connection

- When the host name alone doesn't connect, enter the full address:
  - Nextcloud: `https://cloud.example.com/remote.php/dav`
  - Baikal: `https://dav.example.com/dav.php`
  - Radicale: `https://dav.example.com`, with its port if it has one
  - SOGo: `https://mail.example.com/SOGo/dav`
  - iCloud: `https://caldav.icloud.com`
  - Synology Calendar: the address shown under **CalDAV Account** in Synology Calendar
- A server without TLS needs `http://` in front of its address. The password is then sent unencrypted.
- A CA bundle, a client certificate and its key can be set under **Certificates**.
- When the server refuses a password that worked before, the account asks once more at the first poll after ten minutes. If it's refused again, the account stops asking the server until you enter the new password.
- On Nextcloud and Baikal, a calendar that is both shared with you and delegated to you is listed twice, and its reminders fire for both. Untick one of the two.
- With two accounts set up, a calendar shared between them is in both, its events show twice and its reminders fire for both. Untick it in one account.
- On SOGo, subscribe to a calendar someone shares with you, or it isn't listed. Once you subscribe to one calendar of a person, all others you have rights to are listed too. Untick the ones you don't need.
- On SOGo, turn on **Show alarms** in the properties of each calendar you subscribed to. SOGo hides the reminders of such a calendar otherwise: they don't fire, and changing or moving an entry from Home Assistant removes them for its owner too. A repair notice names the calendars SOGo hides them for.
- On Nextcloud and Baikal, a calendar newly delegated to you shows up after you reload the account.
- When you change the connection, calendars the new server doesn't have are removed from the selection and lose their own settings. If no selected calendar is left, all calendars are included again. A calendar whose path on the server changed counts as a new one and gets new entities, whose IDs can differ from the old ones.

## Options per calendar

Days ahead, Include all-day events, Only busy events and Read-only can also be set for a single calendar. A to-do list or a journal without events only has Read-only.

Only busy events applies to the state, the calendar view, automations and reminders.

## Renaming calendars

- Renaming a calendar or to-do list in Home Assistant renames it on the server, and its other entities follow.
- If the account isn't loaded, the server gets the new name as soon as it is.
- The name of a read-only calendar stays in Home Assistant.
