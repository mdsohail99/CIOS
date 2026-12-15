//! Offline queue + conflict log (spec §11, `docs/desktop/sync-updates.md`).
//!
//! Local-first v1: there is no cloud sync endpoint yet. "Offline" here
//! means **the local API server is unreachable** (not started, crashed,
//! or the machine lost the loopback route — the queue also covers the
//! later cloud case, same shape). While offline:
//!
//! * Ordinary user changes (edit a profile field, save a search, update
//!   a follow-up note, …) are queued durably in SQLite (`outbox` table,
//!   FIFO) and replayed in order on reconnect.
//! * **Auto-apply is DISABLED offline — hard rule, enforced here, not
//!   in the UI.** `enqueue_change` refuses to queue an auto-apply as an
//!   apply: it is converted to a `pending-approval` draft the user must
//!   review on reconnect. `assert_auto_apply_allowed(false)` errors.
//!   No queued auto-apply is ever executed.
//! * Conflicts are never silently overwritten. On replay, if the local
//!   entity changed since the change was queued (`base_version` no
//!   longer matches), a `conflict_log` entry is written. Last-write-wins
//!   is only the *default suggestion* for non-critical fields, and it is
//!   always logged; critical entities (applications, resumes, settings,
//!   modes) require an explicit user choice (`resolve_conflict`) and are
//!   left queued with status `conflict` until then.
//!
//! Location is a user input, nothing more: queued changes carry the
//! location exactly as the user typed it; there is no default location
//! anywhere in this module.

use std::path::Path;

use rusqlite::{params, Connection};
use serde::Serialize;
use thiserror::Error;

/// Entities for which a conflict always requires an explicit user
/// choice — never an automatic last-write-wins.
pub const CRITICAL_ENTITIES: &[&str] = &["applications", "resumes", "settings", "modes"];

/// Operations that count as auto-apply. These are never queued as
/// applies while offline.
pub const AUTO_APPLY_OPERATIONS: &[&str] = &["apply", "submit", "auto_apply", "auto-apply"];

pub fn is_auto_apply_operation(op: &str) -> bool {
    AUTO_APPLY_OPERATIONS.contains(&op)
}

pub fn is_critical_entity(entity_type: &str) -> bool {
    CRITICAL_ENTITIES.contains(&entity_type)
}

/// Auto-apply is allowed only while the backend is reachable.
pub fn auto_apply_allowed(online: bool) -> bool {
    online
}

#[derive(Debug, Error)]
pub enum OfflineQueueError {
    #[error("auto-apply is disabled while offline: the change was converted to a pending-approval draft for review on reconnect")]
    AutoApplyDisabledOffline,
    #[error("database error: {0}")]
    Db(#[from] rusqlite::Error),
    #[error("conflict {0} not found")]
    ConflictNotFound(i64),
    #[error("queued change {0} not found")]
    ChangeNotFound(i64),
    #[error("invalid change: {0}")]
    Invalid(String),
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QueuedChange {
    pub id: i64,
    pub entity_type: String,
    pub entity_id: String,
    pub operation: String,
    pub payload_json: String,
    pub base_version: Option<String>,
    pub status: String,
    pub attempts: i64,
    pub last_error: Option<String>,
    pub created_at: i64,
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct ConflictEntry {
    pub id: i64,
    pub entity_type: String,
    pub entity_id: String,
    pub local_payload_json: String,
    pub server_version: Option<String>,
    pub server_payload_json: Option<String>,
    pub resolution: String,
    pub resolved_at: Option<i64>,
    pub created_at: i64,
}

/// What `enqueue_change` did with the change.
#[derive(Debug, Clone, PartialEq, Eq, Serialize)]
#[serde(rename_all = "snake_case")]
pub enum EnqueueOutcome {
    /// Stored in the outbox for replay on reconnect.
    Queued { id: i64 },
    /// An offline auto-apply: never queued as an apply. Stored as a
    /// `pending-approval` draft for the user to review on reconnect.
    ConvertedToDraft { id: i64 },
}

#[derive(Debug, Clone, Serialize)]
#[serde(rename_all = "camelCase")]
pub struct QueueStatus {
    pub pending: i64,
    pub in_conflict: i64,
    pub failed: i64,
    pub applied: i64,
    pub drafts: i64,
    pub online: bool,
    pub auto_apply_allowed: bool,
}

/// The thing a replay applies changes to. In v1 this is the local
/// FastAPI server (via HTTP from the caller); the trait keeps the queue
/// itself transport-free and unit-testable.
pub trait ReplayTarget {
    /// Current version of the entity, if it exists. Compared against
    /// the change's `base_version` to detect conflicts.
    fn current_version(&self, entity_type: &str, entity_id: &str) -> Option<String>;
    /// Apply one queued change. Returns Err on a failed apply (the
    /// change stays queued with `attempts + 1`).
    fn apply(&mut self, change: &QueuedChange) -> Result<(), String>;
}

pub struct OfflineQueue {
    conn: Connection,
}

impl OfflineQueue {
    pub fn open(path: &Path) -> Result<Self, OfflineQueueError> {
        let conn = Connection::open(path)?;
        conn.execute_batch(
            "PRAGMA journal_mode=WAL;
             PRAGMA foreign_keys=ON;
             CREATE TABLE IF NOT EXISTS outbox (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               entity_type TEXT NOT NULL,
               entity_id TEXT NOT NULL,
               operation TEXT NOT NULL,
               payload_json TEXT NOT NULL,
               base_version TEXT,
               status TEXT NOT NULL DEFAULT 'pending',
               attempts INTEGER NOT NULL DEFAULT 0,
               last_error TEXT,
               created_at INTEGER NOT NULL
             );
             CREATE INDEX IF NOT EXISTS idx_outbox_status ON outbox(status, created_at);
             CREATE TABLE IF NOT EXISTS conflict_log (
               id INTEGER PRIMARY KEY AUTOINCREMENT,
               entity_type TEXT NOT NULL,
               entity_id TEXT NOT NULL,
               local_payload_json TEXT NOT NULL,
               server_version TEXT,
               server_payload_json TEXT,
               resolution TEXT NOT NULL DEFAULT 'unresolved',
               resolved_at INTEGER,
               created_at INTEGER NOT NULL
             );
             CREATE INDEX IF NOT EXISTS idx_conflict_status ON conflict_log(resolution, created_at);",
        )?;
        Ok(Self { conn })
    }

    fn now_unix() -> i64 {
        std::time::SystemTime::now()
            .duration_since(std::time::UNIX_EPOCH)
            .map(|d| d.as_secs() as i64)
            .unwrap_or(0)
    }

    pub fn is_valid_entity_id(entity_id: &str) -> bool {
        !entity_id.is_empty()
            && entity_id.len() <= 128
            && entity_id
                .bytes()
                .all(|b| b.is_ascii_alphanumeric() || b == b'_' || b == b'-')
    }

    /// Queue a change. Hard rule: an auto-apply operation while offline
    /// is never queued as an apply — it becomes a pending-approval
    /// draft. Callers that want to *attempt* an auto-apply must first
    /// call `assert_auto_apply_allowed`.
    pub fn enqueue_change(
        &self,
        entity_type: &str,
        entity_id: &str,
        operation: &str,
        payload_json: &str,
        base_version: Option<&str>,
        online: bool,
    ) -> Result<EnqueueOutcome, OfflineQueueError> {
        if entity_type.is_empty() || entity_id.is_empty() || operation.is_empty() {
            return Err(OfflineQueueError::Invalid(
                "entity_type, entity_id and operation are required".to_string(),
            ));
        }
        if !Self::is_valid_entity_id(entity_id) {
            return Err(OfflineQueueError::Invalid(
                "entity_id contains invalid characters".to_string(),
            ));
        }
        let stored_op = if !online && is_auto_apply_operation(operation) {
            "draft_pending_approval"
        } else {
            operation
        };
        self.conn.execute(
            "INSERT INTO outbox (entity_type, entity_id, operation, payload_json, base_version, status, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, 'pending', ?6)",
            params![entity_type, entity_id, stored_op, payload_json, base_version, Self::now_unix()],
        )?;
        let id = self.conn.last_insert_rowid();
        if stored_op == "draft_pending_approval" {
            Ok(EnqueueOutcome::ConvertedToDraft { id })
        } else {
            Ok(EnqueueOutcome::Queued { id })
        }
    }

    /// Enforce the offline auto-apply ban at the call site. Returns an
    /// error while offline; callers must not proceed with the apply.
    pub fn assert_auto_apply_allowed(online: bool) -> Result<(), OfflineQueueError> {
        if online {
            Ok(())
        } else {
            Err(OfflineQueueError::AutoApplyDisabledOffline)
        }
    }

    pub fn pending(&self) -> Result<Vec<QueuedChange>, OfflineQueueError> {
        let mut stmt = self.conn.prepare(
            "SELECT id, entity_type, entity_id, operation, payload_json, base_version, status, attempts, last_error, created_at
             FROM outbox WHERE status IN ('pending', 'conflict') ORDER BY created_at ASC, id ASC",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(QueuedChange {
                id: r.get(0)?,
                entity_type: r.get(1)?,
                entity_id: r.get(2)?,
                operation: r.get(3)?,
                payload_json: r.get(4)?,
                base_version: r.get(5)?,
                status: r.get(6)?,
                attempts: r.get(7)?,
                last_error: r.get(8)?,
                created_at: r.get(9)?,
            })
        })?;
        rows.collect::<Result<Vec<_>, _>>().map_err(Into::into)
    }

    pub fn status(&self, online: bool) -> Result<QueueStatus, OfflineQueueError> {
        let count = |status: &str| -> Result<i64, OfflineQueueError> {
            Ok(self.conn.query_row(
                "SELECT COUNT(*) FROM outbox WHERE status = ?1",
                params![status],
                |r| r.get(0),
            )?)
        };
        Ok(QueueStatus {
            pending: count("pending")?,
            in_conflict: count("conflict")?,
            failed: count("failed")?,
            applied: count("applied")?,
            drafts: self.conn.query_row(
                "SELECT COUNT(*) FROM outbox WHERE operation = 'draft_pending_approval' AND status = 'pending'",
                [],
                |r| r.get(0),
            )?,
            online,
            auto_apply_allowed: auto_apply_allowed(online),
        })
    }

    pub fn list_conflicts(&self) -> Result<Vec<ConflictEntry>, OfflineQueueError> {
        let mut stmt = self.conn.prepare(
            "SELECT id, entity_type, entity_id, local_payload_json, server_version, server_payload_json, resolution, resolved_at, created_at
             FROM conflict_log ORDER BY created_at DESC, id DESC",
        )?;
        let rows = stmt.query_map([], |r| {
            Ok(ConflictEntry {
                id: r.get(0)?,
                entity_type: r.get(1)?,
                entity_id: r.get(2)?,
                local_payload_json: r.get(3)?,
                server_version: r.get(4)?,
                server_payload_json: r.get(5)?,
                resolution: r.get(6)?,
                resolved_at: r.get(7)?,
                created_at: r.get(8)?,
            })
        })?;
        rows.collect::<Result<Vec<_>, _>>().map_err(Into::into)
    }

    fn log_conflict(
        &self,
        change: &QueuedChange,
        server_version: Option<&str>,
        server_payload_json: Option<&str>,
        resolution: &str,
    ) -> Result<i64, OfflineQueueError> {
        self.conn.execute(
            "INSERT INTO conflict_log (entity_type, entity_id, local_payload_json, server_version, server_payload_json, resolution, created_at)
             VALUES (?1, ?2, ?3, ?4, ?5, ?6, ?7)",
            params![
                change.entity_type,
                change.entity_id,
                change.payload_json,
                server_version,
                server_payload_json,
                resolution,
                Self::now_unix()
            ],
        )?;
        Ok(self.conn.last_insert_rowid())
    }

    fn set_status(
        &self,
        id: i64,
        status: &str,
        last_error: Option<&str>,
    ) -> Result<(), OfflineQueueError> {
        self.conn.execute(
            "UPDATE outbox SET status = ?1, last_error = ?2 WHERE id = ?3",
            params![status, last_error, id],
        )?;
        Ok(())
    }

    /// Replay pending changes in FIFO order against `target`.
    ///
    /// Returns `(applied, conflicts, failed)`. A conflict on a
    /// non-critical entity is resolved with the logged last-write-wins
    /// default (local change applied, conflict logged); a conflict on a
    /// critical entity is left with status `conflict` for an explicit
    /// user choice and is NOT applied.
    pub fn replay<T: ReplayTarget>(
        &self,
        target: &mut T,
    ) -> Result<(usize, usize, usize), OfflineQueueError> {
        let mut applied = 0;
        let mut conflicts = 0;
        let mut failed = 0;
        for change in self.pending()? {
            if change.operation == "draft_pending_approval" {
                // Drafts are for the user to review, never auto-applied.
                continue;
            }
            let current = target.current_version(&change.entity_type, &change.entity_id);
            let conflicted = match (&change.base_version, &current) {
                (Some(base), Some(cur)) => base != cur,
                _ => false,
            };
            if conflicted {
                conflicts += 1;
                if is_critical_entity(&change.entity_type) {
                    self.log_conflict(&change, current.as_deref(), None, "unresolved")?;
                    self.set_status(
                        change.id,
                        "conflict",
                        Some("entity changed since queued; explicit choice required"),
                    )?;
                } else {
                    // Last-write-wins as the *default suggestion* for
                    // non-critical fields — applied AND logged.
                    match target.apply(&change) {
                        Ok(()) => {
                            self.log_conflict(
                                &change,
                                current.as_deref(),
                                None,
                                "last_write_wins_local",
                            )?;
                            self.set_status(change.id, "applied", None)?;
                            applied += 1;
                        }
                        Err(e) => {
                            self.set_status(change.id, "failed", Some(&e))?;
                            self.conn.execute(
                                "UPDATE outbox SET attempts = attempts + 1 WHERE id = ?1",
                                params![change.id],
                            )?;
                            failed += 1;
                        }
                    }
                }
                continue;
            }
            match target.apply(&change) {
                Ok(()) => {
                    self.set_status(change.id, "applied", None)?;
                    applied += 1;
                }
                Err(e) => {
                    self.set_status(change.id, "failed", Some(&e))?;
                    self.conn.execute(
                        "UPDATE outbox SET attempts = attempts + 1 WHERE id = ?1",
                        params![change.id],
                    )?;
                    failed += 1;
                }
            }
        }
        Ok((applied, conflicts, failed))
    }

    /// Resolve an unresolved conflict explicitly. `choice` is `mine`
    /// (apply the queued local change) or `theirs` (drop it). The
    /// resolution is written to the conflict log; nothing is silent.
    pub fn resolve_conflict<T: ReplayTarget>(
        &self,
        conflict_id: i64,
        choice: &str,
        target: &mut T,
    ) -> Result<String, OfflineQueueError> {
        if choice != "mine" && choice != "theirs" {
            return Err(OfflineQueueError::Invalid(
                "choice must be 'mine' or 'theirs'".to_string(),
            ));
        }
        let entry = self.conn.query_row(
            "SELECT id, entity_type, entity_id, local_payload_json, server_version, server_payload_json, resolution, resolved_at, created_at
             FROM conflict_log WHERE id = ?1",
            params![conflict_id],
            |r| {
                Ok(ConflictEntry {
                    id: r.get(0)?,
                    entity_type: r.get(1)?,
                    entity_id: r.get(2)?,
                    local_payload_json: r.get(3)?,
                    server_version: r.get(4)?,
                    server_payload_json: r.get(5)?,
                    resolution: r.get(6)?,
                    resolved_at: r.get(7)?,
                    created_at: r.get(8)?,
                })
            },
        ).map_err(|e| match e {
            rusqlite::Error::QueryReturnedNoRows => OfflineQueueError::ConflictNotFound(conflict_id),
            other => OfflineQueueError::Db(other),
        })?;
        if entry.resolution != "unresolved" {
            return Ok(format!(
                "conflict {} was already resolved as {}",
                conflict_id, entry.resolution
            ));
        }
        let resolution = if choice == "mine" {
            "resolved_mine"
        } else {
            "resolved_theirs"
        };
        if choice == "mine" {
            // Re-apply the local payload as a synthetic change.
            let change = QueuedChange {
                id: 0,
                entity_type: entry.entity_type.clone(),
                entity_id: entry.entity_id.clone(),
                operation: "update".to_string(),
                payload_json: entry.local_payload_json.clone(),
                base_version: entry.server_version.clone(),
                status: "pending".to_string(),
                attempts: 0,
                last_error: None,
                created_at: Self::now_unix(),
            };
            target.apply(&change).map_err(OfflineQueueError::Invalid)?;
        }
        self.conn.execute(
            "UPDATE conflict_log SET resolution = ?1, resolved_at = ?2 WHERE id = ?3",
            params![resolution, Self::now_unix(), conflict_id],
        )?;
        // The queued change behind the conflict is now settled too.
        self.conn.execute(
            "UPDATE outbox SET status = 'applied' WHERE entity_type = ?1 AND entity_id = ?2 AND status = 'conflict'",
            params![entry.entity_type, entry.entity_id],
        )?;
        Ok(format!("conflict {conflict_id} resolved as {resolution}"))
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::collections::HashMap;

    struct MapTarget {
        versions: HashMap<(String, String), String>,
        applied: Vec<QueuedChange>,
        fail: bool,
    }
    impl MapTarget {
        fn new() -> Self {
            Self {
                versions: HashMap::new(),
                applied: vec![],
                fail: false,
            }
        }
    }
    impl ReplayTarget for MapTarget {
        fn current_version(&self, t: &str, id: &str) -> Option<String> {
            self.versions.get(&(t.to_string(), id.to_string())).cloned()
        }
        fn apply(&mut self, c: &QueuedChange) -> Result<(), String> {
            if self.fail {
                return Err("target down".to_string());
            }
            self.applied.push(c.clone());
            self.versions.insert(
                (c.entity_type.clone(), c.entity_id.clone()),
                c.base_version.clone().unwrap_or_else(|| "v2".to_string()),
            );
            Ok(())
        }
    }

    fn mem_queue() -> OfflineQueue {
        let q = OfflineQueue::open(Path::new(":memory:")).unwrap();
        q
    }

    #[test]
    fn auto_apply_is_disabled_offline_and_converted_to_draft() {
        let q = mem_queue();
        let outcome = q
            .enqueue_change(
                "applications",
                "app-1",
                "auto_apply",
                "{\"job\":\"x\"}",
                Some("v1"),
                false,
            )
            .unwrap();
        assert!(matches!(outcome, EnqueueOutcome::ConvertedToDraft { .. }));
        let pending = q.pending().unwrap();
        assert_eq!(pending.len(), 1);
        assert_eq!(pending[0].operation, "draft_pending_approval");
        // The guard errors while offline, passes while online.
        assert!(OfflineQueue::assert_auto_apply_allowed(false).is_err());
        assert!(OfflineQueue::assert_auto_apply_allowed(true).is_ok());
        assert!(!auto_apply_allowed(false));
    }

    #[test]
    fn ordinary_change_queues_offline_and_replays_on_reconnect() {
        let q = mem_queue();
        let outcome = q
            .enqueue_change(
                "saved_searches",
                "s-1",
                "update",
                "{\"query\":\"nurse\"}",
                Some("v1"),
                false,
            )
            .unwrap();
        assert!(matches!(outcome, EnqueueOutcome::Queued { .. }));
        let mut target = MapTarget::new();
        target
            .versions
            .insert(("saved_searches".into(), "s-1".into()), "v1".into());
        let (applied, conflicts, failed) = q.replay(&mut target).unwrap();
        assert_eq!((applied, conflicts, failed), (1, 0, 0));
        assert_eq!(target.applied.len(), 1);
        assert!(q.pending().unwrap().is_empty());
    }

    #[test]
    fn non_critical_conflict_uses_logged_last_write_wins() {
        let q = mem_queue();
        q.enqueue_change(
            "saved_searches",
            "s-1",
            "update",
            "{\"query\":\"chef\"}",
            Some("v1"),
            false,
        )
        .unwrap();
        let mut target = MapTarget::new();
        // Server moved on since the change was queued.
        target
            .versions
            .insert(("saved_searches".into(), "s-1".into()), "v2".into());
        let (applied, conflicts, failed) = q.replay(&mut target).unwrap();
        assert_eq!((applied, conflicts, failed), (1, 1, 0));
        let log = q.list_conflicts().unwrap();
        assert_eq!(log.len(), 1);
        assert_eq!(log[0].resolution, "last_write_wins_local");
    }

    #[test]
    fn critical_conflict_requires_explicit_choice_and_is_not_applied() {
        let q = mem_queue();
        q.enqueue_change(
            "applications",
            "app-9",
            "update",
            "{\"status\":\"interview\"}",
            Some("v1"),
            false,
        )
        .unwrap();
        let mut target = MapTarget::new();
        target
            .versions
            .insert(("applications".into(), "app-9".into()), "v2".into());
        let (applied, conflicts, failed) = q.replay(&mut target).unwrap();
        assert_eq!((applied, conflicts, failed), (0, 1, 0));
        assert!(
            target.applied.is_empty(),
            "critical conflict must NOT auto-apply"
        );
        let log = q.list_conflicts().unwrap();
        assert_eq!(log[0].resolution, "unresolved");
        // Explicit choice resolves it.
        let msg = q.resolve_conflict(log[0].id, "mine", &mut target).unwrap();
        assert!(msg.contains("resolved_mine"));
        assert_eq!(target.applied.len(), 1);
        assert_eq!(q.list_conflicts().unwrap()[0].resolution, "resolved_mine");
    }

    #[test]
    fn drafts_are_never_auto_applied_on_replay() {
        let q = mem_queue();
        q.enqueue_change(
            "applications",
            "app-2",
            "apply",
            "{\"job\":\"y\"}",
            Some("v1"),
            false,
        )
        .unwrap();
        let mut target = MapTarget::new();
        let (applied, conflicts, failed) = q.replay(&mut target).unwrap();
        assert_eq!((applied, conflicts, failed), (0, 0, 0));
        assert!(target.applied.is_empty());
        assert_eq!(q.status(false).unwrap().drafts, 1);
    }
}
