# Current task follows Today reordering

Dragging a different actionable Today task into first place now updates the Current task card. Previously, saving the Overview/all-open order pinned the previous Current task, and an earlier explicit selection could also override the new order.

The backend now compares the first pending task assigned to Today before and after a saved reorder. If that first task changes and no focus session owns the card, it selects the new first task for the current day. The response includes the updated day/current value, so the existing interface renders the change immediately.

- Applies to Today and Overview/all-open reorder requests, including existing move controls that use the same service.
- Running and paused focus sessions keep their task, session identity, elapsed time and duration.
- Reordering Tomorrow or Backlog tasks does not change Current task. Waiting tasks cannot become Current task.
- Task IDs, scheduled dates, project links, calendar bookings and task contents are not rewritten.
- Saved selection survives reopening. Replayed saves cannot restore an older order or selection; invalid/stale lists remain atomic.

## Verification

The regression reproduces against the previous implementation in both Today and all-open scopes. With this fix, 70 focused Python tests passed, including 7 new regression methods plus existing manual workflows, Backlog ordering, rollover, workday and focus coverage:

```sh
PYTHONPATH=src:tests python3 -m unittest test_reorder_current_task test_manual_workflows test_backlog_order test_daily_rollover test_workday test_focus_extend test_focus_home -q
```

Tests use temporary SQLite storage and fixed clocks. No personal data, connected providers or live services are involved. This change has not been deployed or visually verified in the owner's installed Mac/VPS workspace.

## Installed-workspace acceptance

Apply the `save_task_order` change to the installed backend after comparing its current source with this version and retaining a rollback copy. Restart through that installation's existing service mechanism. Do not replace its database or import demo records.

With no running or paused focus session, drag a real task scheduled for Today above the previous first Today task in Overview. Confirm the card switches to that same task ID immediately and after reload. Repeat in My tasks / Today. Reordering Tomorrow or Backlog should not switch the card; repeat a Today reorder while a focus session is running or paused and confirm the timer is preserved. Only claim live completion after those checks pass.
