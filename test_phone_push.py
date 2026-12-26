"""One reading of a sender's answer (v5.51).

`_push_notify` never raises: a refused delivery comes back as
{"ok": False}. Modules that took "it did not raise" for "it was delivered"
silenced the alert for good after one failure."""
import unittest

import phone_push as PP


class Outcome(unittest.TestCase):
    def test_the_answers_push_notify_really_gives(self):
        ntfy_down = {"ok": False, "configured": True, "providers": {"ntfy": {"ok": False}}}
        self.assertEqual(PP.outcome({"ok": True, "configured": True}), PP.SENT)
        self.assertEqual(PP.outcome(ntfy_down), PP.FAILED)
        self.assertEqual(PP.outcome({"ok": False, "error": "no push provider configured",
                                     "configured": False}), PP.OFF)

    def test_plain_answers(self):
        self.assertEqual(PP.outcome(True), PP.SENT)
        self.assertEqual(PP.outcome(False), PP.FAILED)
        # a wired lambda answers None when no push service is set up
        self.assertEqual(PP.outcome(None), PP.OFF)

    def test_send_passes_the_words_and_survives_a_sender_that_raises(self):
        got = []
        self.assertEqual(PP.send(lambda t, m, priority=0: got.append((t, m, priority)) or {"ok": True},
                                 "T", "M", priority=1), PP.SENT)
        self.assertEqual(got, [("T", "M", 1)])

        def boom(t, m):
            raise RuntimeError("down")
        self.assertEqual(PP.send(boom, "T", "M"), PP.FAILED)
        self.assertEqual(PP.send(None, "T", "M"), PP.OFF)


if __name__ == "__main__":
    unittest.main()
