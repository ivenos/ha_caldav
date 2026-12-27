# Supported servers, apps and features

ha_caldav supports a defined set of servers and apps, and the features of CalDAV.

Supported servers:

- Nextcloud
- iCloud
- Baikal
- Synology Calendar
- Radicale
- SOGo

Of Nextcloud, the current and the previous major version are supported, of Baikal, Radicale and SOGo the current release. iCloud and Synology Calendar are supported without tests against a real server.

Supported apps, meaning the data they write to the server:

- Apple Calendar and Reminders
- Nextcloud Calendar, Tasks and Deck
- Thunderbird
- DAVx⁵ with Fossify Calendar or Tasks.org
- Synology Calendar in the browser
- SOGo in the browser
- Home Assistant, with ha_caldav or the built-in CalDAV integration

Supported features: what CalDAV and iCalendar offer for events, to-dos and journal entries, including invitations, free/busy, sharing and delegation where the server offers them. Features beyond the data on the server, such as own tools for Assist or a sync with other integrations, are out of scope.

When a supported server gets something wrong:

- ha_caldav works around it only with reads and with the changes the user asked for. It doesn't change anything else on the server to find out how the server behaves, not even for a moment.
- Where that can't settle a case, ha_caldav refuses it with a clear reason, and the fix belongs in the server.

For other servers and apps:

- A wrong result is a bug only when a user reports it with data from their own calendar. Where a simple check tells such data apart, the fix may be a refusal with a clear reason.
- What works today may stay. Code that only serves other servers or apps may be removed.
- Security issues count for every server and app.

## Rationale and alternatives

ha_caldav connects Home Assistant to the calendars, to-do lists and journals on a CalDAV server. Every server it handles, every app whose data it reads and writes and every feature adds code and tests, and every review checks them again.

The alternative is to handle every CalDAV server, whatever any app writes, and any feature. ha_caldav handles a defined set instead, because it aims to bring CalDAV to Home Assistant in full, on the servers and apps people commonly use: a server of their own, a NAS or iCloud, from a phone, a computer or the browser. Every other server or app costs code, tests and review time for few users. This way reviews, tests and fixes go to the servers and apps people use, and ha_caldav can drop code and tests that only serve other servers and apps.

## Drawbacks

- Data from another app can come out wrong without a warning until someone reports it.
- Xandikos and other servers aren't tested.
- A rare case, such as changing a share on Baikal by another name of the account than the one it was made with, gets a refusal until the server is fixed.
