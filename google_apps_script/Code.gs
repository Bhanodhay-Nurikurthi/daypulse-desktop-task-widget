/**
 * DayPulse <-> Google Tasks Two-Way Sync Bridge (Google Apps Script)
 *
 * One-time setup (~2 minutes, no Google Cloud Console, no 7-day expiry):
 *  1. Open https://script.google.com and click "New project".
 *  2. Replace the default code with this entire file and change API_KEY below
 *     to your own random secret phrase (save the same key in DayPulse Settings).
 *  3. On the left sidebar, click "+" next to "Services", pick "Tasks API",
 *     and click "Add".
 *  4. Click "Deploy" -> "New deployment":
 *       - Select type: "Web app"
 *       - Execute as: "Me"
 *       - Who has access: "Anyone"  (protected by your API_KEY below)
 *  5. Click "Deploy", authorize your Google account once, and copy the
 *     Web app URL (ends in /exec).
 *  6. Paste the Web app URL and API_KEY into DayPulse -> Manage & Stats ->
 *     Settings -> Google Tasks Sync, then click "Save & Test".
 */

const API_KEY = "CHANGE_ME_TO_A_LONG_RANDOM_SECRET";

function _json(obj) {
  return ContentService
    .createTextOutput(JSON.stringify(obj))
    .setMimeType(ContentService.MimeType.JSON);
}

function _authorized(key) {
  if (!API_KEY || API_KEY === "CHANGE_ME_TO_A_LONG_RANDOM_SECRET") {
    return { ok: false, error: "Set a custom API_KEY at the top of Code.gs before deploying." };
  }
  if (!key || String(key) !== String(API_KEY)) {
    return { ok: false, error: "Unauthorized: API key mismatch." };
  }
  return { ok: true };
}

function _listAllTaskLists() {
  const lists = [];
  let pageToken = null;
  do {
    const res = Tasks.Tasklists.list({ maxResults: 100, pageToken: pageToken || undefined });
    if (res.items && res.items.length) {
      for (const item of res.items) {
        lists.push({ id: item.id, title: item.title });
      }
    }
    pageToken = res.nextPageToken || null;
  } while (pageToken);
  return lists;
}

function _resolveTaskList(listName) {
  const targetName = (listName || "DayPulse").trim();
  const lists = _listAllTaskLists();

  if (!targetName || targetName.toLowerCase() === "my tasks" || targetName === "@default") {
    const def = Tasks.Tasklists.get("@default");
    return { id: def.id, title: def.title, lists: lists };
  }

  for (const item of lists) {
    if (item.title.trim().toLowerCase() === targetName.toLowerCase()) {
      return { id: item.id, title: item.title, lists: lists };
    }
  }

  // Create the dedicated list automatically on first sync.
  const created = Tasks.Tasklists.insert({ title: targetName });
  lists.push({ id: created.id, title: created.title });
  return { id: created.id, title: created.title, lists: lists };
}

function _normalizeDue(dueDateStr) {
  if (!dueDateStr) return undefined;
  const s = String(dueDateStr).trim();
  if (/^\d{4}-\d{2}-\d{2}$/.test(s)) {
    return s + "T00:00:00.000Z";
  }
  return undefined;
}

function _pullTasks(listId, completedMinIso) {
  const out = [];
  let pageToken = null;
  do {
    const params = {
      maxResults: 100,
      showCompleted: true,
      showHidden: true,
      showDeleted: false,
      pageToken: pageToken || undefined,
    };
    // NOTE: Intentionally omit completedMin because Google Tasks API excludes
    // all needsAction (active) tasks whenever completedMin is supplied.
    const res = Tasks.Tasks.list(listId, params);
    if (res.items && res.items.length) {
      for (const t of res.items) {
        if (!t.id || t.deleted) continue;
        out.push({
          id: t.id,
          title: t.title || "",
          notes: t.notes || "",
          status: t.status || "needsAction",
          due: t.due ? String(t.due).slice(0, 10) : null,
          updated: t.updated || "",
          completed: t.completed || null,
          hidden: Boolean(t.hidden),
        });
      }
    }
    pageToken = res.nextPageToken || null;
  } while (pageToken);
  return out;
}

function _applyOps(listId, ops) {
  const results = [];
  for (const op of ops || []) {
    try {
      if (op.op === "create") {
        const body = { title: String(op.title || "").trim() };
        if (op.notes) body.notes = String(op.notes);
        const due = _normalizeDue(op.due);
        if (due) body.due = due;
        const created = Tasks.Tasks.insert(body, listId);
        results.push({
          op: "create",
          ok: true,
          localKey: op.localKey || "",
          id: created.id,
          updated: created.updated || "",
          status: created.status || "needsAction",
        });
      } else if (op.op === "update" && op.id) {
        const patch = {};
        if (op.title !== undefined) patch.title = String(op.title).trim();
        if (op.notes !== undefined) patch.notes = String(op.notes);
        if (op.due !== undefined) {
          const due = _normalizeDue(op.due);
          if (due) patch.due = due;
        }
        if (op.status === "completed") {
          patch.status = "completed";
        } else if (op.status === "needsAction") {
          patch.status = "needsAction";
          patch.completed = null;
        }
        const updated = Tasks.Tasks.patch(patch, listId, String(op.id));
        results.push({
          op: "update",
          ok: true,
          localKey: op.localKey || "",
          id: updated.id,
          updated: updated.updated || "",
          status: updated.status || "needsAction",
        });
      } else if (op.op === "complete" && op.id) {
        const updated = Tasks.Tasks.patch({ status: "completed" }, listId, String(op.id));
        results.push({
          op: "complete",
          ok: true,
          outboxId: op.outboxId || null,
          id: updated.id,
          updated: updated.updated || "",
          status: "completed",
        });
      } else if (op.op === "reopen" && op.id) {
        const updated = Tasks.Tasks.patch(
          { status: "needsAction", completed: null },
          listId,
          String(op.id)
        );
        results.push({
          op: "reopen",
          ok: true,
          outboxId: op.outboxId || null,
          id: updated.id,
          updated: updated.updated || "",
          status: "needsAction",
        });
      } else if (op.op === "delete" && op.id) {
        try {
          Tasks.Tasks.remove(listId, String(op.id));
        } catch (err) {
          // Ignore 404 / already deleted remotely
        }
        results.push({
          op: "delete",
          ok: true,
          outboxId: op.outboxId || null,
          id: String(op.id),
        });
      } else {
        results.push({ op: op.op || "unknown", ok: false, error: "Invalid operation" });
      }
    } catch (err) {
      results.push({
        op: op.op || "unknown",
        ok: false,
        outboxId: op.outboxId || null,
        localKey: op.localKey || "",
        id: op.id || "",
        error: String(err && err.message ? err.message : err),
      });
    }
  }
  return results;
}

function doGet(e) {
  const params = (e && e.parameter) || {};
  const auth = _authorized(params.key);
  if (!auth.ok) return _json(auth);
  try {
    const resolved = _resolveTaskList(params.listName || "DayPulse");
    return _json({
      ok: true,
      serverTime: new Date().toISOString(),
      listId: resolved.id,
      listTitle: resolved.title,
      lists: resolved.lists,
    });
  } catch (err) {
    return _json({ ok: false, error: String(err && err.message ? err.message : err) });
  }
}

function doPost(e) {
  let payload = {};
  try {
    payload = JSON.parse((e && e.postData && e.postData.contents) || "{}");
  } catch (err) {
    return _json({ ok: false, error: "Invalid JSON body." });
  }

  const auth = _authorized(payload.key);
  if (!auth.ok) return _json(auth);

  try {
    const action = payload.action || "ping";
    const resolved = _resolveTaskList(payload.listName || "DayPulse");

    if (action === "ping") {
      return _json({
        ok: true,
        serverTime: new Date().toISOString(),
        listId: resolved.id,
        listTitle: resolved.title,
        lists: resolved.lists,
      });
    }

    if (action === "sync") {
      const opResults = _applyOps(resolved.id, payload.ops || []);
      const completedMin = payload.completedMin || undefined;
      const tasks = _pullTasks(resolved.id, completedMin);
      return _json({
        ok: true,
        serverTime: new Date().toISOString(),
        listId: resolved.id,
        listTitle: resolved.title,
        opResults: opResults,
        tasks: tasks,
      });
    }

    return _json({ ok: false, error: "Unknown action: " + action });
  } catch (err) {
    return _json({ ok: false, error: String(err && err.message ? err.message : err) });
  }
}
