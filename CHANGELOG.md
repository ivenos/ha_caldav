# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/), and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [1.8.2] - 2026-12-30

### Fixed

- With Home Assistant 2027.1, which reads calendars with a newer icalendar, events with an end, duration, repeat rule or excluded date that can't be read are still shown and can be edited.

## [1.8.1] - 2026-12-30

### Fixed

- Events and to-dos whose time zone lists its clock changes on one line, as some sync tools write it, are shown again. They were missing since 1.7.0 ([#128]).

## [1.8.0] - 2026-12-27

### Fixed

- On SOGo, a calendar shared with you is listed once, as before 1.7.0, and its entities and settings are kept (#125). The second set of entities 1.7.0 added for it is removed, so change automations and dashboards that name one of those, usually ending in `_2`.
- On SOGo, changes to a series with changed dates reach the attendees, and every answer to one of its dates reaches the organizer. SOGo doesn't pass on an answer to the whole series once one of its dates has an answer of its own, so `respond_to_invitation` refuses it then.
- On SOGo, a change to one date reaches the attendees when someone answered another date, and so does a new description of one date.
- On SOGo, a change to a whole series that has changed dates is mailed to attendees outside the server, not only the changed dates.
- On SOGo, changing only your reminders no longer replaces the ones of the attendees.
- An attendee taken off one date of a series no longer keeps it when nobody else is invited to that date, on Nextcloud and Baikal.
- A change to a whole series, such as a new title, other attendees or its cancellation, also reaches the dates someone only answered. A changed date keeps what differs from the series.
- On Nextcloud and Baikal, setting one date of a series to `cancelled` with `update_event` cancels that date for the attendees. Baikal canceled the whole series for them, Nextcloud nothing. Attendees you invite later see it canceled too.
- An answer to one date of a series reaches an organizer on Nextcloud or Baikal when another date is canceled.
- On Nextcloud and Baikal, a change to one date of a series still reaches the attendees after one of them deleted the series.
- On Nextcloud and Baikal, a whole-day series you were taken off one date of can be answered and changed again.
- On Nextcloud and Baikal, an answer of an attendee invited to several single dates of a series reaches the organizer for each of them.
- On Nextcloud and Baikal, a date of a series can be deleted when you're invited to that date only, and the organizer sees you declined.
- On SOGo, deleting one date of a series with changed dates you're invited to declines that date only.
- On SOGo, a date of a whole-day series changed on SOGo's web page can be changed, answered and deleted from Home Assistant.
- On SOGo, the web page no longer shows a date of a whole-day weekly series that was changed or deleted with "this and all future".
- Changing "this and all future" events twice from the same date no longer overwrites the series split off the first time, and works more than twelve times along one series.
- Saving "this and all future" again after an error no longer moves the series a second time. A date the series no longer has is refused, when deleting too. A date after the end of the series used to be accepted without saving anything.
- The last date of a series can be moved to a later time with "this and all future" in `update_event`.
- A changed date keeps its own guests, reminders, attachments and other details when the series is ended there by turning off the repeat for "this and all future".
- A new organizer given for "this and all future" is also set on the changed dates, which Nextcloud refused otherwise.
- A series without a time zone keeps its deleted dates when it's moved into the hour that daylight saving time skips.
- A repeating to-do from Nextcloud Tasks with a due time repeats by local time, so ticking it off no longer puts it on another day or an hour off.
- A repeating to-do whose rule names its days, such as weekly on Monday, keeps its end and its deleted dates when its due date is moved to another day.
- Changing the due date of a to-do moves a reminder set to that time along, as Apple Reminders sets it.
- The due date of a to-do can be moved to before its start, and the start moves along as in Nextcloud Tasks. A to-do from Apple Reminders keeps start and due date the same.
- Ticking off a repeating to-do no longer ticks off its next date as well when another app just ticked it off or the server took too long to answer, also when it has a start but no due date.
- Ticking off a repeating to-do in the list that your phone already ticked off no longer ends in an error.
- Ticking off a repeating to-do no longer skips a date of a repeating subtask you had already ticked off.
- A repeating to-do can be moved to a date that was deleted from it before, or completed in Thunderbird, with or without a time.
- A repeating to-do that ends on a certain day no longer gains a day when its due date gets a later time and then becomes whole-day.
- A to-do from Nextcloud Tasks keeps the day it starts on when its due date becomes whole-day.
- A repeating event or to-do from another app whose rule ends on a date without a time can still be changed on its last day.
- `get_invitations` no longer returns canceled invitations.
- `get_invitations`, `search_journals` and `search_events` with only a start or an end leave out whole-day entries of the day before and after in Home Assistant's time zone.
- `get_calendar_shares` no longer lists the owner of a Nextcloud calendar that has a public link.
- `export_ics` with a `uid` keeps the map location of an event from Apple Calendar intact.
- `create_calendar` for journal entries is refused on SOGo, which made a calendar for events and to-dos instead.
- `create_event` and `update_event` accept an empty `description` or `location`, as `search_events` returns it.
- `import_ics` no longer hangs for hours when the server goes away in the middle of a large import, and says how many entries are left on the calendar. A text line that doesn't belong to any property is named as the reason.
- `search_events` leaves out the placeholder Apple Calendar stores for "no reminder", which `update_event` and `create_event` refused.
- When the server doesn't allow a change, the error says so. When an item changed on the server in the meantime, it says that saving again overwrites that change.
- Ticking off a repeating to-do clears its box, and a "To-do item completed" trigger fires for it.
- Reopening a to-do you ticked off by mistake no longer sends its reminder again.
- The reminder of a new to-do is no longer left out when you just ticked off another one with a reminder at the same time.
- A new subtask from another app is listed after the sorted subtasks of its parent, not above them, and a sorted subtask always below its parent.
- An item added to a to-do list soon after you dragged another one to the end is listed last, not above it.
- Dragging an item in a to-do list no longer writes every item again after another app added a subtask, which took half a minute on a large list.
- Moving a series whose dates from a certain one on were deleted or changed no longer loses its last date, or brings back a date cut off in Nextcloud Calendar.
- Moving a whole-day series with an end set in Nextcloud Calendar no longer loses its last date or adds one.
- Moving "this and all future" events from a date you made whole-day no longer loses the last date of the series or adds one.
- Moving a monthly or yearly series with an end to another day no longer loses its last date, nor does giving a whole-day series with an end a time in a time zone west of UTC.
- West of UTC, changing how a whole-day series repeats no longer removes its last date.
- A new repeat interval for a series from another app, such as every second Tuesday of the month in Nextcloud Calendar, no longer puts it on every Tuesday or another day of the month.
- Moving a series on several dates a month from another app, such as every second and fourth Tuesday, to another day in the calendar dialog is refused. It dropped every date but one a month.
- Moving a series on the last weekday of the month, every weekday or a weekday of the year from another app to a day its rule doesn't give is refused in the calendar dialog, as it became a plain monthly, daily or yearly one. So is changing its day and its repeat interval at once, which dropped the day picked.
- Moving a monthly or yearly series to another day or weekday keeps its deleted dates deleted and its changed dates changed.
- Moving the start of a daily or weekly series by whole intervals, such as a weekly one by a week, leaves its deleted and changed dates on their days. A deleted date used to show again, and one that wasn't deleted went missing.
- A monthly or yearly to-do moved to another month keeps its last date and its deleted dates.
- On Nextcloud, the last date of a series with an end is shown and reminded of after you moved it to a later week.
- On SOGo, a shared calendar keeps the name you give it, without the owner's address added.
- On SOGo, several changes to an event within the same second all reach the attendees.
- On SOGo, changing an event in a shared calendar where you may add events but not change them is refused, and so is answering a single date of a series there. Where you may also respond to events, SOGo reported success without saving the change, and "this and all future" added the later dates twice.
- A recurrence rule that can't be read, an attendee without an email address, several addresses in one entry or an address with a name such as `Bob <bob@example.com>` are refused with a clear error.
- A login or error page from a proxy no longer removes the calendars of an account and their settings.
- On Baikal, a calendar with a daily event older than about ten years is no longer unavailable.
- Home Assistant only asks for a new password once the server refused one that worked before for a second time. SOGo refuses every login for a few minutes after its database restarted.
- A calendar or to-do list that becomes unavailable while the other one of the same calendar still works is named in the log.
- After the database of Baikal is restored from a backup, changes show again.
- A reminder that comes due the day after its event or later, such as "1 day after" or one snoozed past midnight, fires.
- A reminder at a fixed time of a repeating event no longer comes twice when another reminder is due at the same moment.
- On SOGo, moving an event with attendees no longer cancels it for them when the server refuses the move.
- Unticking a calendar in the options while the server doesn't list another one, such as one shared with you, no longer removes that one too.
- A user name with letters such as "ü" or "Ł" can log in to Baikal.
- An account set up with the address of a single calendar keeps working after that calendar is deleted, and takes a new password then.
- A redirect to the full address of the same server is followed on a domain with letters such as "ü".
- A calendar of another account you unticked no longer comes back when you save the options while the server doesn't list it.
- After a selected calendar was deleted on the server, ticking every calendar in the options includes calendars added later again.
- Automations that start with an event on a calendar keep working after you untick or delete another calendar of the account or change **Read-only**. With the `calendar.event_started` and `calendar.event_ended` triggers they also do when the server wasn't available while Home Assistant started.
- When you get or lose the right to change a calendar shared with you, Home Assistant follows without a reload of the account.
- On SOGo, a selected calendar you unsubscribe from and subscribe to again keeps its entities and settings.
- Calendars someone no longer shares with you are removed even when the server couldn't say so at startup.
- The calendars of an account are no longer reloaded when the server fails once to list the ones another account shares.

### Added

- SOGo is supported again ([#125]).
- When SOGo hides the reminders of a calendar, a repair notice names it and says how to show them.
- Setup says so when the server answers but has no CalDAV at the address, instead of "Failed to connect".
- When the server doesn't answer, the error of a failed change says that, instead of only pointing to the log.

## [1.7.0] - 2026-12-23

### Security

- On Baikal, sharing with a user name or email address that contains `?` or `#` is refused instead of sharing with the account named by the part before it.

### Removed

- **Breaking:** SOGo and Xandikos are no longer supported.
- **Breaking:** A repeating event with extra dates or a change for all later dates from another app can only be changed or deleted as a whole series in Home Assistant.
- **Breaking:** A repeating event with an exclusion rule from another app can no longer be changed from a later date on, moved or given another rule in Home Assistant.
- **Breaking:** A repeating to-do with extra dates or an exclusion rule from another app can no longer be ticked off or get another start or due date in Home Assistant.
- The repair notice that a server can't report what changed is gone.
- Attachment names are only read from the standard `FILENAME` parameter.

### Changed

- **Breaking:** An event with attendees, including an invitation from someone else, can no longer be copied and can only be moved to another calendar of the same account.
- **Breaking:** An invitation from someone else can be changed or deleted for the whole series or one occurrence, but no longer from a later occurrence on.
- Changing only the reminders of a series with attendees from a later occurrence on is refused, as the attendees would later get those occurrences twice.
- Changing or deleting a repeating event from a later date onwards is refused when another app deleted that date in the meantime, instead of splitting the series there.
- The setup and options dialogs say CalDAV Complete, so they're told apart from the built-in CalDAV integration.
- The account options list the calendars by name, as the list of calendars with their own settings does.
- A calendar with repeating events that have reminders is read faster, as a series is only read as far ahead as its reminders can come due. While the server can't be reached, the reminders read before fire up to a day past the days ahead instead of up to 35 days.

### Fixed

- Reminders read before the server went down reach the reminder entity too, instead of only the `ha_caldav_reminder` event once the calendar is unavailable.
- A long to-do list or a full calendar updates faster after a change, as only the events and to-dos that changed are processed again.
- After the connection is changed to a server with other calendar paths, the account no longer keeps the selection and settings of calendars that are gone.
- Sharing or unsharing a calendar someone else shared with you gives a clear message instead of a server error.
- `search_events` finds a text in upper or lower case and a UID in full, as the to-do and journal searches do, and within a start and end returns only the occurrences that contain the text.
- A calendar renamed in Home Assistant while its account wasn't loaded is renamed on the server once the account loads.
- A calendar view kept to open faster takes far less memory, and one with many events opens faster the second time too.
- Calendars that can't report what changed, such as Deck boards in Nextcloud, no longer cause an error in the server log on every poll ([#97]).
- Moving a repeating event in the Home Assistant dialog keeps the parts of its rule the dialog can't show, such as every weekday, its weekdays in another time zone, and its deleted and changed dates.
- Moving a monthly series in the Home Assistant dialog is refused where it would change the rule: to a day the rule doesn't give, to another week for a weekday such as the second Tuesday from Nextcloud Calendar, or by some days when it repeats on several days of the month, such as the 7th and the 21st.
- Renaming a series from an occurrence another length or an all-day time was given to no longer passes that on to the rest, and a new length reaches an occurrence that was moved.
- Moving a series or making it all-day no longer moves an occurrence that was made all-day to the day before, and an edit from such an occurrence on keeps the days of the rest.
- Making a series all-day, or renaming one without a time zone, in the Home Assistant dialog keeps its last day, and an occurrence that was moved earlier keeps its day. A series in another time zone keeps the days shown.
- The last day picked for a repeating event with a time in the Home Assistant dialog is kept. The series could end a day early west of UTC, in another time zone or from an occurrence moved earlier, and move its end on by a day with a later edit east of UTC.
- `update_event` with only an end, from a moved occurrence on, makes the events as long as from the start of that occurrence to the new end, instead of far too long.
- Changing a description or location in Home Assistant drops the old formatted description, map pin and coordinates other apps stored with it, also in journal entries, and changing something else keeps them.
- Changing the time of a repeating event in the Home Assistant dialog from an occurrence another app moved to another day keeps the series on its own weekday instead of moving it there, picking another day moves the series to the day picked, and neither shows that occurrence twice.
- When the first date of a repeating event was canceled, changing or deleting it from the first date left applies to the whole series, so an invitation from someone else can be changed or deleted and renaming one you organize keeps the attendees' answers.
- A repeating to-do with a day excluded by another app no longer skips an occurrence when ticked off, and can be renamed again.
- Removing the completed to-dos of a list no longer deletes open subtasks, such as a repeating one that moved on when its parent was ticked off.
- A due time changed in Nextcloud Tasks no longer shifts by the UTC offset when the to-do is changed in Home Assistant.
- A repeating to-do that starts before it's due, as Tasks.org and Nextcloud Tasks write it, stays on its weekday or day of the month when ticked off, and keeps the time between start and due date across daylight saving time changes.
- An occurrence of a repeating to-do is completed only once when it's ticked off twice at once, together with its parent, or on another device before Home Assistant reads the list again.
- A repeating to-do with occurrences completed in Thunderbird shows the next one left.
- Ticking off a repeating to-do moves a reminder at a fixed time, as Apple Reminders sets it, along.
- To-dos without a position are listed where Nextcloud Tasks and Tasks.org show them, and the first drag no longer writes every to-do of the list.
- Two changes to to-dos sent at the same time, such as ticking off a parent while renaming a subtask, no longer undo each other.
- `todo.update_item` with nothing to change no longer writes the to-do to the server.
- Switching a repeating to-do between all-day and timed keeps its excluded days, its last day and the occurrences another app changed.
- A repeating to-do due far in the future that excludes its first occurrence no longer empties the whole list.
- A to-do whose repeat or exclusion rule has an interval of 0 no longer stops the account from loading, and a repeat rule on a day its months don't have, such as February 30, no longer slows down every poll.
- A series another app wrote in minutes, such as every 1440 minutes, now shows as long as it repeats at most hourly.
- A to-do copy that fails part way is taken back without notifying the attendees.
- A field that a template left empty is read as left out: `time_zone` in `create_event` and `update_event`, `status` in `create_journal` and `update_journal`, and `uid` in `export_ics`, which then exports the whole calendar. Spaces around a `time_zone` or the name in `delete_calendar` no longer matter.
- On Baikal, `unshare_calendar` takes back a share with an account whose user name is an email address, an address that starts with `MAILTO:` in capitals works, and sharing again under the other name of an account, its user name or its email address, gives a clear message instead of a server error.
- On Nextcloud, a calendar can be shared, shared again and taken back by email address, on 35.0.4 too and with `mailto:` in front, instead of saying that the account is unknown. An address that two accounts have is refused instead of sharing with one of them.
- On Nextcloud, a share with a group is listed by the group's name, spaces included, and can be taken back by that name. When a user and a group carry the same name, taking back a share by that name is refused instead of removing the user's share.
- A repeating event or to-do created or changed to repeat on days that leave out its start or due date, such as weekly on Wednesday from a Monday, begins on the first of those days, so every app shows the same dates.
- A new time for a repeating event that another app started on a day its rule doesn't repeat on, such as a Monday start of a series on Wednesdays, keeps the series on its days, in the Home Assistant dialog and by action, instead of moving it to Mondays or being refused.
- Changing the time or day of a repeating to-do moves the days other apps excluded, the occurrences they changed and the end of the series with it, as it does for events.
- A repeating to-do with a time whose end another app wrote as a date is shown and ticked off through that last day.
- Unpacking the release zip by hand no longer leaves `manifest.json` readable only by the user who unpacked it.
- A calendar you share with someone who delegated their calendars to you no longer makes every poll list all calendars again.
- Adding or clearing the start of a repeating to-do keeps when it's due, across daylight saving time changes and for an occurrence another app changed too, and is refused where its rule can't keep it.
- A to-do with an all-day start from another app can be given a due time in Home Assistant: the start moves to midnight that day, and becomes all-day again when the due loses its time.
- A title, description or location with a backslash, a code such as `%2C` or a comma another app didn't escape, such as `Main St 1, Berlin`, is shown in full and saved as written.
- Changing an event or to-do in Home Assistant keeps a link with a code such as `%2C`, a category with a comma, and the line breaks another app put in its title or location.
- `set_calendar_color` called on a to-do list, or on a calendar and its to-do list together, also gives the calendar the new color in Home Assistant when it had one of its own there.

### Added

- The release zip carries a signed record of its build.
- Diagnostics show for each calendar whether it can report what changed.

## [1.6.2] - 2026-11-25

### Changed

- A calendar view opens faster when the events in it have not changed since it was last shown ([#76]).

## [1.6.1] - 2026-11-15

### Fixed

- An account could get stuck setting up when the server kept sending an answer without ever finishing it ([#70]).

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
- Changing or deleting an event took minutes on a large iCloud calendar ([#31]).

## [1.5.0] - 2026-10-08

### Changed

- Completing, reopening or deleting a to-do does the same to its subtasks, as in Nextcloud Tasks ([#24]).
- A recurring event can be switched between all-day and timed.
- A series can be split at a date that was added to it by hand.
- Series with "this and all later" exceptions from Apple Calendar or Outlook can be edited.
- Setting the alarms of an event replaces its email and fixed-time alarms too.
- A time with a UTC offset is stored in the time zone of Home Assistant.

### Fixed

- iCloud calendars with events were unavailable on Home Assistant 2026.10 ([#27]).
- A time with a UTC offset was stored with a time zone no other app understands.

### Added

- Subtasks for to-dos, and more fields such as start, priority, progress, categories and reminders ([#24]).
- Search the to-dos of a list with all their details ([#24]).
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

- Editing and deleting failed with "This item changed on the server" behind a proxy that compresses responses, such as Caddy or Apache ([#21]).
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
- Calendars and to-do lists are named after the calendar alone, without the account in front, so Assist finds them by that name ([#14]).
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

- A request timeout option, 30 seconds by default and up to 120 ([#2]).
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

[Unreleased]: https://github.com/ivenos/ha_caldav/compare/v1.8.2...HEAD
[1.8.2]: https://github.com/ivenos/ha_caldav/compare/v1.8.1...v1.8.2
[1.8.1]: https://github.com/ivenos/ha_caldav/compare/v1.8.0...v1.8.1
[1.8.0]: https://github.com/ivenos/ha_caldav/compare/v1.7.0...v1.8.0
[1.7.0]: https://github.com/ivenos/ha_caldav/compare/v1.6.2...v1.7.0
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
[#128]: https://github.com/ivenos/ha_caldav/issues/128
[#125]: https://github.com/ivenos/ha_caldav/issues/125
[#97]: https://github.com/ivenos/ha_caldav/issues/97
[#76]: https://github.com/ivenos/ha_caldav/issues/76
[#70]: https://github.com/ivenos/ha_caldav/issues/70
[#31]: https://github.com/ivenos/ha_caldav/issues/31
[#27]: https://github.com/ivenos/ha_caldav/issues/27
[#24]: https://github.com/ivenos/ha_caldav/issues/24
[#21]: https://github.com/ivenos/ha_caldav/issues/21
[#14]: https://github.com/ivenos/ha_caldav/issues/14
[#2]: https://github.com/ivenos/ha_caldav/issues/2
