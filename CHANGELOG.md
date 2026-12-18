# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

### Security

- On Baikal, sharing a calendar again by an email address no longer changes the share of another account whose address only looks like it.
- On Baikal, sharing with a user name or email address that contains `?` or `#` is refused instead of sharing with the account named by the part before it.

### Removed

- **Breaking:** SOGo and Xandikos are no longer supported.
- **Breaking:** A repeating event with extra dates or a change for all later dates from another app can only be changed or deleted as a whole series in Home Assistant.
- **Breaking:** A repeating event with an exclusion rule from another app can no longer be changed from a later date on, moved or given another rule in Home Assistant.
- **Breaking:** A repeating to-do with extra dates or an exclusion rule from another app can no longer be ticked off or get another start or due date in Home Assistant.
- The repair notice that a server can't report what changed is gone.
- Attachment names are only read from the standard `FILENAME` parameter.

### Changed

- An event with attendees, including an invitation from someone else, can no longer be copied and can only be moved to another calendar of the same account.
- An invitation from someone else can be changed or deleted for the whole series or one occurrence, but no longer from a later occurrence on.
- Changing only the reminders of a series with attendees from a later occurrence on is refused, as the attendees would later get those occurrences twice.
- The setup and options dialogs say CalDAV Complete, so they're told apart from the built-in CalDAV integration.
- The account options list the calendars by name, as the list of calendars with their own settings does.
- A calendar with repeating events that have reminders is read faster, as a series is only read as far ahead as its reminders can come due. While the server can't be reached, the reminders read before fire up to a day past the days ahead instead of up to 35 days.

### Fixed

- A calendar you can reach more than once, such as one shared with you by someone who delegated their calendars to you, is listed once, keeps its entities when one of the ways to it is taken back, and its reminders fire once.
- After the connection is changed to a server with other calendar paths, the account no longer keeps the selection and settings of calendars that are gone.
- Sharing or unsharing a calendar someone else shared with you gives a clear message instead of a server error.
- On Nextcloud, sharing a calendar again by email with the same access no longer says the account is unknown.
- A calendar renamed in Home Assistant while its account wasn't loaded is renamed on the server once the account loads.
- A calendar view kept to open faster is dropped once it goes unread for two poll intervals, instead of holding memory until the next reload.
- Calendars that can't report what changed, such as Deck boards in Nextcloud, no longer cause an error in the server log on every poll (#97).
- Moving a repeating event in the Home Assistant dialog keeps the parts of its rule the dialog can't show, such as every weekday.
- Moving a repeating event of another time zone in the Home Assistant dialog keeps its weekday.
- Other apps no longer show the old description, map pin or coordinates after the description or location is changed in Home Assistant.
- Changing an event in Home Assistant keeps the language and links other apps stored with a description or location that wasn't changed.
- Changing the description of a journal entry no longer leaves the old formatted description of other apps behind.
- Changing the time of a repeating event in the Home Assistant dialog from an occurrence another app moved to another day keeps the series on its own weekday instead of moving it there, picking another day moves the series to the day picked, and neither shows that occurrence twice.
- Moving a repeating event that another app set to several days of the month, such as the 7th and the 21st, by a day in the Home Assistant dialog is refused instead of dropping all but one of the days.
- When the first date of a repeating event was canceled, changing or deleting it from the first date left applies to the whole series, so an invitation from someone else can be changed or deleted and renaming one you organize keeps the attendees' answers.
- A repeating to-do with a day excluded by another app no longer skips an occurrence when ticked off, and can be renamed again.
- Two changes to to-dos sent at the same time, such as ticking off a parent while renaming a subtask, no longer undo each other.
- Ticking off a repeating to-do twice at once, in the list or by action, or together with its parent, no longer completes two occurrences.
- `todo.update_item` with nothing to change no longer writes the to-do to the server.
- Switching a repeating to-do between all-day and timed keeps the days excluded from it.
- A repeating to-do due far in the future that excludes its first occurrence no longer empties the whole list.
- A to-do whose repeat or exclusion rule has an interval of 0 no longer stops the account from loading.
- A repeat rule on a day its months don't have, such as February 30, no longer slows down every poll.
- A series another app wrote in minutes, such as every 1440 minutes, now shows as long as it repeats at most hourly.
- A calendar delegated to you keeps its entities when the server once fails to list the delegations at startup.
- A to-do copy that fails part way is taken back without notifying the attendees.
- `export_ics` with a `uid` that a template left empty exports the whole calendar.
- `create_event` and `update_event` read a `time_zone` that a template left empty as left out, and find one with spaces around it.
- `create_journal` and `update_journal` read an empty `status` as the event actions do instead of refusing it.
- `delete_calendar` finds a calendar by a name with spaces around it.
- On Baikal, a calendar can be shared again and unshared under the other name of an account, its user name or its email address, without a server error.
- On Nextcloud, sharing or unsharing with a user given as a `mailto:` address no longer does nothing.
- Sharing a calendar by email address, changing that share and taking it back work again on Nextcloud 35.0.4, which no longer takes the address in place of the account.
- Sharing with an address that starts with `MAILTO:` in capitals works on Baikal and Nextcloud like one with `mailto:`.
- On Nextcloud, a share with a group is listed by the group's name, spaces included, and can be taken back by that name. When a user and a group carry the same name, taking back a share by that name is refused instead of removing the user's share.
- A location, description or title another app wrote with a comma it didn't escape, such as `Main St 1, Berlin`, is shown in full and kept when the event is changed in Home Assistant.
- A location, description or title that ends in a backslash is no longer shown and saved with `eof` added.
- Switching a repeating event between all-day and timed from the first date left after canceled ones no longer moves the series later by one date for each canceled one.
- A repeating event created or changed to repeat on days that leave out its start, such as weekly on Wednesday from a Monday, starts on the first of those days, so every app shows the same dates.
- A new time for a repeating event that another app started on a day its rule doesn't repeat on, such as a Monday start of a series on Wednesdays, keeps the series on its days, in the Home Assistant dialog and by action, instead of moving it to Mondays or being refused.
- Changing the time or day of a repeating to-do moves the days other apps excluded, the occurrences they changed and the end of the series with it, as it does for events.
- A repeating to-do in a time zone such as America/New_York no longer shows an hour late in summer time after an excluded first date, and changing its title there no longer moves it by an hour.
- A repeating to-do with a time whose end another app wrote as a date is shown and ticked off through that last day, and making a timed repeating to-do all-day keeps its last day.
- Unpacking the release zip by hand no longer leaves `manifest.json` readable only by the user who unpacked it.
- A calendar you can reach a second way after the account loaded, such as one you share with someone who delegated their calendars to you, no longer makes every poll list all calendars again.
- A calendar shared with you by someone who delegated their calendars to you goes back to the delegation once their calendars answer again, even after Home Assistant restarted more than once while they didn't.
- A delegated calendar keeps its name, such as "Team (admin)", while Home Assistant reaches it through a share because the delegator's calendars don't answer.
- Changing or deleting a repeating event from a canceled date before every date left, by action or from an outdated view, applies to the whole series instead of splitting it.
- A repeating to-do keeps the occurrences another app changed when it's switched between all-day and timed.
- Clearing or adding the start of a repeating to-do keeps the due date of an occurrence another app changed.
- Clearing the start of a repeating to-do without a time zone keeps its excluded dates when its due date has a time zone.
- Adding or clearing the start of a repeating to-do keeps the days it's due on, and is refused where its rule can't keep them.
- Adding or clearing the start of a repeating to-do whose start and due date are in different time zones keeps its due times across daylight saving time changes.
- Ticking off a repeating to-do whose start and due date are in different time zones keeps the time between them across daylight saving time changes.
- A to-do with an all-day start from another app can be given a due time in Home Assistant: the start moves to midnight that day, and becomes all-day again when the due loses its time.
- A repeating to-do created or changed to repeat on days that leave out its due date, such as weekly on Wednesday from a Monday, is due on the first of those days, so every app shows the same dates.
- A title, description or location with a backslash, such as a Windows path, or with a code such as `%2C` is shown and saved as written.
- Changing an event or to-do in Home Assistant keeps the language and links of an unchanged description or location with a backslash in it.
- Changing an event or to-do in Home Assistant keeps a link with a code such as `%2C` and no longer splits a category with a comma.
- Changing an event or to-do in Home Assistant keeps the line breaks another app put in its title or location, which the edit dialog shows on one line.

### Added

- The release zip carries a signed record of its build.
- Diagnostics show for each calendar whether it can report what changed.

## [1.6.2] - 2026-11-25

### Changed

- A calendar view opens faster when the events in it have not changed since it was last shown (#76).

## [1.6.1] - 2026-11-15

### Fixed

- An account could get stuck setting up when the server kept sending an answer without ever finishing it (#70).

## [1.6.0] - 2026-11-13

### Changed

- Only administrators can list who a calendar is shared with.
- A delegated calendar can only be deleted or shared by its owner.
- The settings of a single to-do list or journal only offer Read-only.
- Importing a calendar file no longer sends invitations to the people in it.
- Changing only the reminders of an event or to-do, or the order of a to-do list, no longer notifies the attendees.
- Moving an event you organize asks the attendees to answer again.
- Copying an event or a to-do to another calendar no longer notifies the attendees.
- An invitation from someone else can be moved to another calendar but no longer copied.
- Subtasks without a manual order are listed right under their parent.
- When another app changed only the current occurrence of a recurring to-do, the list shows that occurrence, and an edit in Home Assistant changes it.

### Fixed

- A password or user name with umlauts or other non-English characters was rejected.
- Canceled events turned the calendar on and set off automations and reminders.
- Setup failed on Home Assistant 2026.10 and newer when the server listed a calendar without a name.
- Moving an event or a to-do to another calendar canceled it for the other attendees, or declined the invitation.
- Moving an invitation on SOGo reported an error although it had moved.
- Changing an event from Apple Calendar broke its map location.
- The address of a web page was accepted as an account without any calendars.
- The address of Radicale's web interface did not lead to the calendars.
- A delegated calendar that could not be read made every calendar look writable.
- After one failed check for changes, every poll downloaded the whole calendar again.
- A reminder fired a second time when another reminder was added to the event.
- Reminders slowed down Home Assistant on very large calendars.
- Some to-dos from other apps could not be ticked off or renamed.
- Import, export and the journal actions did nothing on the to-do list of a calendar that also has events.
- To-dos without a manual order changed places after every edit on Radicale.
- Reopening a to-do that is listed as its own parent failed.
- Ticking off a to-do that someone else organizes counted as a new version of it.
- After splitting a series, moving the earlier part added a second event on the day of the split.
- Sharing a calendar on Nextcloud by email address reported an error although it worked, and the share could not be taken back by that address.
- Events could be written into a calendar that only holds journal entries.
- Asking when other people are busy on a server without scheduling gave a message about invitations.
- Reminders further ahead than the days ahead, such as one week before, never fired.
- Calendar triggers, searches and the calendar view missed all-day events and events without a time zone in some time zones.
- Editing an event with attendees but no organizer sent them invitations.
- SOGo listed a calendar delegated to you twice.
- An account could be set up a second time by entering the address of one of its calendars.
- A server without TLS entered without http:// got a certificate error.
- After a password change on the server, every calendar kept trying the old password until Nextcloud blocked Home Assistant.
- Setup and re-authentication said "Failed to connect" when the server blocked logins after too many attempts.
- The setup form lost the address and user name after an error.
- Completing a recurring to-do with an extra date moved the days it repeats on.
- Clearing the due date of a repeating to-do without a start ended the series.
- Errors about the start and due date of a to-do talked about events.
- An empty priority, classification, status or progress in the to-do actions was rejected instead of clearing it.
- To-dos without a title did not show up.
- Changing a series from an added date on moved the later events and undid the next changed one.
- On SOGo, a change made in the same second as the last check stayed hidden until the next one.
- One to-do with a date far outside the calendar made the whole to-do list unavailable, and searching the to-dos failed.
- A series repeating every few minutes through one of its rules slowed down Home Assistant instead of being left out.
- A series with a broken rule on the server could make Home Assistant hang.
- A move or an import whose answer never came could leave a copy behind that blocked the next try.
- Asking when you are busy found nothing on Radicale.
- An empty attendee list, category or attachment in the event and journal actions wrote broken entries.
- A calendar could be created without a name.
- A calendar or journal entry could be created with a name of only spaces.
- Time zones written with an event ended in 2038, so other apps could show later summer times an hour off.
- Dragging a to-do failed halfway when another app had written a line of an item twice.
- Dragging a to-do someone else organizes counted as a new version of it.
- Reminders a day or a week ahead fired an hour off across a change to or from summer time.
- Two reminders of one series that came due at the same moment fired only once.
- A reminder fired again after changing the series from that occurrence on.
- A delegated calendar lost its entities after the server once failed to list the delegations.
- The repair for a clash with the built-in CalDAV integration only appeared or went away after a restart.
- After a calendar was deleted on the server, new calendars were no longer picked up with every calendar ticked.
- A second user on a server that does not say whose account it is was refused as already set up.
- The calendar choice in the options did not show its explanation.
- An invalid recurrence rule, an empty or unreadable import or a refused password showed an untranslated message.
- The repair for a clash with the built-in CalDAV integration missed the same account entered under another address.
- A change whose answer never came stayed hidden until the next check although the server had stored it.
- On SOGo, asking when a calendar is busy reported a server error instead of saying that SOGo cannot tell.
- Importing into a calendar that cannot hold that kind of item reported a server error.
- After the server was down, a calendar checked more often than every 15 minutes stayed unavailable for up to an hour.
- A reminder set to repeat without a pause fired many times at once.
- Ticking off a repeating to-do could move it onto a day the series leaves out.
- Giving a repeating all-day to-do a time, or taking it away, left the end of the series in a form other apps may misread.
- Reopening a subtask again after a failed try left a parent further up ticked off.
- Asking when people are busy with an empty list of people asked the server about an empty address.
- Sharing with a blank user name reported a server error.
- An email reminder without attendees was saved with no address to send it to on servers that know no email address for the account.
- Changing the rule of a series that another app changed from two dates on showed the details of the wrong change later on.
- Editing one occurrence of a series that another app changed from some date on moved the later occurrences by an hour after a change to or from summer time.
- Your own calendar showed up a second time when you act for an account you shared it with.
- When another app deleted the current occurrence of a recurring to-do, the list still showed it.
- On servers that know no email address for the account, changing a series from some date on asked everyone to answer again.
- Some Spanish, Italian and French descriptions of the actions were misleading.

### Added

- Each calendar gets a reminder entity that automations can use as a trigger in the editor.
- An option to leave out events that show as free and invitations you declined or passed on.

## [1.5.1] - 2026-10-11

### Fixed

- Listing invitations on Radicale gave nothing instead of a clear message.
- Changing or deleting an event took minutes on a large iCloud calendar (#31).

## [1.5.0] - 2026-10-08

### Changed

- Completing, reopening or deleting a to-do does the same to its subtasks, as in Nextcloud Tasks (#24).
- A recurring event can be switched between all-day and timed.
- A series can be split at a date that was added to it by hand.
- Series with "this and all later" exceptions from Apple Calendar or Outlook can be edited.
- Setting the alarms of an event replaces its email and fixed-time alarms too.
- A time with a UTC offset is stored in the time zone of Home Assistant.

### Fixed

- iCloud calendars with events were unavailable on Home Assistant 2026.10 (#27).
- A time with a UTC offset was stored with a time zone no other app understands.

### Added

- Subtasks for to-dos, and more fields such as start, priority, progress, categories and reminders (#24).
- Search the to-dos of a list with all their details (#24).
- Move or copy a to-do with its subtasks to another list.
- Import, export and the calendar color also work on a list without events.
- A reminder that comes due fires the event `ha_caldav_reminder`.
- Events can be created in another time zone, or moved to one.
- Attachments on events, to-dos and journal entries, as links or files.
- Reminders at a fixed time and by email.
- List the invitations you have not answered, and answer a single occurrence.
- Ask the server when other people are busy.
- Calendars that another account delegated to you show up too.
- Journal entries can be created, changed, deleted and searched.
- Share a calendar with another account, on Nextcloud and Baikal.
- List all events of a time span without a search text.
- Events show as confirmed or tentative on Home Assistant 2026.10 and newer.

## [1.4.2] - 2026-10-02

### Fixed

- Editing and deleting failed with "This item changed on the server" behind a proxy that compresses responses, such as Caddy or Apache (#21).
- `update_event` and `delete_event` failed after another app had changed the event.

## [1.4.1] - 2026-10-01

### Changed

- The integration uses the caldav, icalendar and vobject versions that Home Assistant ships, instead of fixed ones.

### Fixed

- On Home Assistant 2026.10 the built-in CalDAV integration failed to load next to this one, until the restart after this update.

## [1.4.0] - 2026-09-26

### Security

- Login data is no longer sent on from https to plain http on another host.
- New items get random IDs instead of ones that contain the network address of the host.
- Session cookies are hidden in the debug log.

### Removed

- **Breaking:** The account device is gone, and its area carries over to the calendars and to-do lists. Point automations, scripts and labels at them instead.

### Changed

- **Breaking:** Renaming a calendar or to-do list in Home Assistant renames it on the server, for every other app too.
- Calendars and to-do lists are named after the calendar alone, without the account in front, so Assist finds them by that name (#14).
- A write is refused when the item changed on the server in the meantime, and a new item never overwrites an existing one.
- Reading a calendar takes one request instead of two.
- A recurrence rule that repeats more often than hourly is refused.
- An import with unreadable or conflicting entries is refused as a whole instead of stored in part.
- Moving an event that has no ID is refused.
- An empty text in an action clears its field.
- An event can be copied out of a read-only calendar.
- A series split off from an occurrence keeps its links to other events.
- The actions exist right from startup, also while an account is still connecting.
- With every calendar ticked in the options, new calendars on the server are included again.
- Deleting a calendar also removes its own options.
- The options explain the calendar selection and what read-only covers.
- Setup messages and errors are translated in all five languages.

### Fixed

- Moving a series or changing its rule dropped its exceptions and canceled occurrences.
- Moving a series to another weekday from one occurrence onwards was refused.
- "Does not repeat" did not end a series.
- A series with an end date could lose its last occurrence or end a day early.
- A series split in two kept the full number of repeats instead of the remaining ones.
- "This and following" on a moved occurrence shifted the series instead of applying the edit.
- Deleting or splitting from the first occurrence left an empty series behind.
- An occurrence of a very old series could not be edited.
- A new organizer was set on one occurrence only instead of the whole series.
- The revision number of an event changed when it should not, for example on events organized by someone else.
- One series with an unusual rule could take down the whole calendar or hang the setup.
- A broken time zone on one event shifted later events in the same zone.
- Setting alarms removed email alarms.
- The calendar state did not move on to the next event when one ended.
- A recurring to-do moved on when renamed, or landed on an excluded date when completed.
- Renaming a to-do could clear its progress.
- Two edits of one to-do in a row undid each other.
- A to-do completed in SOGo disappeared from the list.
- Text like "COMPLETED:3 of 5" in a description was changed.
- A second edit of the same item right after the first was refused.
- Writes and deletes behind a redirect were lost or wrongly reported as done.
- A failed move left a copy behind.
- A lookup that timed out read the whole calendar instead.
- Deleting a calendar could remove the to-do list of another calendar.
- `delete_calendar` on the only included calendar brought back all others, and both calendar actions ignored read-only.
- An empty `recurrence_id` from a template was refused.
- A calendar deleted on the server stayed unavailable forever instead of being removed.
- Renaming a selected calendar removed its entities.
- The options form could be blocked by an old empty selection, and calendars of the same name looked alike in it.
- One calendar without a readable color removed the colors of the whole account.
- Setup found no calendars when the server URL redirected.
- Setup gave up on a refused login without trying the address the server points to.
- A rejected password was not always recognized, so no new one was asked for.
- The same server spelled differently counted as another server.
- An unreachable server made setup and the options dialog wait twice as long.
- Accounts with more than ten calendars opened new connections on every poll.
- After a downgrade, the stored settings were migrated the wrong way.
- Diagnostics left out calendars with similar paths.
- Wording in the French, Spanish and Italian translations.

### Added

- `delete_event` deletes an event, one occurrence of a series, or an occurrence and all later ones.
- Calendar names stay in sync: a rename on the server shows in Home Assistant, and a rename in Home Assistant goes to the server.
- A calendar created on the server shows up by itself when all calendars are included.
- `search_events` returns each occurrence of a series when given a start and an end.
- Reconfigure also takes a new password.
- Setup names an invalid URL, a missing certificate file or a failed secure connection instead of an unexpected error.
- Calendar colors given as color names are recognized.

## [1.3.1] - 2026-09-16

### Changed

- The English UI spells the event status "Canceled".

### Added

- The integration shows its own icon and logo in Home Assistant instead of a placeholder.

## [1.3.0] - 2026-09-08

### Changed

- A calendar or to-do list keeps showing its last result for up to three failed polls before it becomes unavailable.
- A new password is only asked for when nothing else explains the failed login.
- Servers that cannot report changes are no longer asked for them on every poll.

### Fixed

- A space after the server URL or the username broke the connection.

### Added

- A request timeout option, 30 seconds by default and up to 120 (#2).
- The certificate paths sit in a collapsed "Certificates" section during setup.
- A new account is named `username@host`, so two accounts with the same username can be told apart.
- `search_events` returns the extra event details such as attendees, alarms and categories.
- Diagnostics show how up to date each calendar and to-do list is.

## [1.2.0] - 2026-08-08

### Security

- Setup no longer follows a redirect away from https, and login data is not sent to another host.
- Diagnostics hide the password, the account address and the certificate paths.

### Changed

- One account can no longer be set up twice under two spellings of its address.
- An edit is refused when the item changed on the server in the meantime.
- A calendar without events or without to-dos no longer gets an entity for them.
- Diagnostics show what each calendar can hold, its color and whether it is read.

### Fixed

- Ticking off a to-do could delete an event that shared its ID.
- Text containing `COMPLETED:` and digits was changed when saved.
- Every edit counted as two revisions.
- A to-do with a doubled recurrence rule could not be completed.
- Events could not be found on some servers, iCloud among them.
- An event with attendees but no organizer could not be deleted on servers such as Baikal.
- A series with an end date gained or lost its last occurrence, depending on the time zone.
- One broken item could make the whole calendar unavailable.
- A recurrence rule whose calculation never finishes was not refused.
- Events were saved without the definition of their time zone, which some servers reject.
- An export of a single item had line endings that some apps refuse.
- An attendee name with a quotation mark showed extra characters.

### Added

- Edit and delete one occurrence of a series, an occurrence and all later ones, or the whole series.
- More event details as attributes: alarms, attendees, organizer, link, categories, status and more.
- Actions `create_event` and `update_event`, which can set all of these details.
- Actions `search_events` and `get_free_busy`.
- Actions `move_event`, `import_ics` and `export_ics`.
- Actions `create_calendar`, `delete_calendar` and `set_calendar_color`.
- Action `respond_to_invitation` to accept or decline an invitation.
- To-dos can be reordered by dragging.
- Completing a recurring to-do moves it to its next date instead of closing the series.
- Options per calendar, next to the ones for the whole account.
- Reconfigure moves an account to another address without losing its entities.
- Client certificate, key and CA bundle for the connection.
- A bare host name is enough for setup, the CalDAV address is found by itself.
- Each calendar only gets the entities it can hold, and is read-only when the server says so.
- A repair notice when the server cannot report changes, and when the same account is also set up in the built-in CalDAV integration.

## [1.1.0] - 2026-08-03

### Added

- Calendars take their color from the server.
- A color picked or cleared in Home Assistant overrides the server.
- Colors are understood in all common notations.
- Diagnostics list the color of each calendar.

## [1.0.0] - 2026-07-19

### Added

- Edit and delete calendar events, not just create them.
- Apply an edit or a deletion to one occurrence, to it and all later ones, or to the whole series.
- To-do lists with due dates and descriptions.
- Completing a recurring to-do moves it to its next due date.
- An edit made on the server in the meantime is noticed instead of overwritten.
- The calendar is only read again when something changed on the server.
- Diagnostics, with addresses and login data hidden.
- Options for calendar selection, poll interval, days ahead, all-day events and read-only.
- German, Spanish, French and Italian translations.

## [0.1.0] - 2026-07-15

### Added

- A calendar entity per CalDAV calendar, with create, edit and delete in the Home Assistant calendar view.
- Change or remove one occurrence of a series, an occurrence and all later ones, or the whole series.
- A to-do list entity per calendar, with due dates and descriptions.
- Setup with a connection check, and a new login when the password changes.
- Options for calendar selection, poll interval, days ahead, all-day events and read-only.
- English and German translations.

[Unreleased]: https://github.com/ivenos/ha_caldav/compare/v1.6.2...HEAD
[1.6.2]: https://github.com/ivenos/ha_caldav/compare/v1.6.1...v1.6.2
[1.6.1]: https://github.com/ivenos/ha_caldav/compare/v1.6.0...v1.6.1
[1.6.0]: https://github.com/ivenos/ha_caldav/compare/v1.5.1...v1.6.0
[1.5.1]: https://github.com/ivenos/ha_caldav/compare/v1.5.0...v1.5.1
[1.5.0]: https://github.com/ivenos/ha_caldav/compare/v1.4.2...v1.5.0
[1.4.2]: https://github.com/ivenos/ha_caldav/compare/v1.4.1...v1.4.2
[1.4.1]: https://github.com/ivenos/ha_caldav/compare/v1.4.0...v1.4.1
[1.4.0]: https://github.com/ivenos/ha_caldav/compare/v1.3.1...v1.4.0
[1.3.1]: https://github.com/ivenos/ha_caldav/compare/v1.3.0...v1.3.1
[1.3.0]: https://github.com/ivenos/ha_caldav/compare/v1.2.0...v1.3.0
[1.2.0]: https://github.com/ivenos/ha_caldav/compare/v1.1.0...v1.2.0
[1.1.0]: https://github.com/ivenos/ha_caldav/compare/v1.0.0...v1.1.0
[1.0.0]: https://github.com/ivenos/ha_caldav/compare/v0.1.0...v1.0.0
[0.1.0]: https://github.com/ivenos/ha_caldav/releases/tag/v0.1.0
