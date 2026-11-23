"""Deterministic model of IDF 6.0.2 second-chance TX queue interleaving.

This is an algorithm model, not an execution of SDK code or a board test.
"""
import unittest


class QueueInterleaving(unittest.TestCase):
    def test_pointer_queue_assert_after_isr_drains(self):
        busy, pending = True, []  # Old frame A is transmitting.
        pending.append("B")  # Sender observes busy and enqueues B.
        self.assertEqual(pending.pop(0), "B")  # A IRQ starts B.
        busy = False  # B IRQ finishes before task resumes.
        if not busy:  # Task's second CAS succeeds.
            busy = True
            self.assertEqual(pending, [])  # SDK line 607 assertion.

    def test_copy_queue_locked_recheck_handles_already_sent(self):
        pending, occupied = ["B"], True
        pending.pop(0)  # ISR starts B.
        occupied = False  # ISR finishes B.
        # Copy-queue driver tests hardware and queue together under its lock.
        manual_start = not occupied and bool(pending)
        self.assertFalse(manual_start)


if __name__ == "__main__":
    unittest.main()
