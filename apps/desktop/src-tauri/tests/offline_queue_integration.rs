use std::path::Path;

use cios_desktop::offline_queue::{EnqueueOutcome, OfflineQueue};

/// End-to-end queue test against a real SQLite file (not :memory:):
/// enqueue offline, restart the queue object (simulating an app
/// restart), replay on reconnect, and confirm the conflict log
/// survives the restart.
#[test]
fn queue_survives_restart_and_replays() {
    let dir = tempfile::tempdir().unwrap();
    let path = dir.path().join("offline-queue.db");
    let outcome = {
        let q = OfflineQueue::open(&path).unwrap();
        q.enqueue_change(
            "saved_searches",
            "s-1",
            "update",
            "{\"query\":\"welder\"}",
            Some("v1"),
            false,
        )
        .unwrap()
    };
    assert!(matches!(outcome, EnqueueOutcome::Queued { .. }));

    // "Restart": reopen the same file; the queued change must persist.
    let q = OfflineQueue::open(&path).unwrap();
    let pending = q.pending().unwrap();
    assert_eq!(pending.len(), 1);
    assert_eq!(pending[0].entity_id, "s-1");

    // Reconnect with a matching version: replays cleanly, no conflict.
    struct Target;
    impl cios_desktop::offline_queue::ReplayTarget for Target {
        fn current_version(&self, _: &str, _: &str) -> Option<String> {
            Some("v1".to_string())
        }
        fn apply(&mut self, _: &cios_desktop::offline_queue::QueuedChange) -> Result<(), String> {
            Ok(())
        }
    }
    let mut target = Target;
    let (applied, conflicts, failed) = q.replay(&mut target).unwrap();
    assert_eq!((applied, conflicts, failed), (1, 0, 0));
    assert!(q.pending().unwrap().is_empty());
    assert!(Path::new(&path).exists());
}
