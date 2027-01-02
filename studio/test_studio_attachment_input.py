"""Targeted attachment key events with a simulated Windows message queue."""
import unittest
from unittest.mock import patch

import studio_image_outbox as outbox


class AttachmentInputTests(unittest.TestCase):
    def test_attachment_uses_shift_insert_and_restores_keyboard_state(self):
        from unittest.mock import Mock
        api=Mock()
        with patch.object(outbox,"_user",api), \
             patch.object(outbox.win32process,"GetWindowThreadProcessId",return_value=(55,1234)), \
             patch.object(outbox,"dispatch") as dispatch:
            outbox._paste_action(404,1234,lambda:True)
            events=[c.args for c in dispatch.call_args_list]
            self.assertEqual([e[2] for e in events],[0x2D,0x2D])
            self.assertEqual([e[1] for e in events],[0x100,0x101])
            self.assertTrue(all(e[0]==404 and e[3]&0x01000000 for e in events))
            self.assertEqual([(c.args[0][16],c.args[0][160],c.args[0][17])
                              for c in api.SetKeyboardState.call_args_list],[(128,128,0),(0,0,0)])
            self.assertEqual([c.args[-1] for c in api.AttachThreadInput.call_args_list],[True,False])

    def test_busy_shift_does_not_transfer_or_change_modifiers(self):
        from unittest.mock import Mock
        api=Mock()
        def pressed(state):
            state[16]=128
            return True
        api.GetKeyboardState.side_effect=pressed
        with patch.object(outbox,"_user",api), \
             patch.object(outbox.win32process,"GetWindowThreadProcessId",return_value=(55,1234)), \
             patch.object(outbox,"dispatch") as dispatch:
            with self.assertRaisesRegex(outbox.ImageOutboxError,"人工操作"):
                outbox._paste_action(404,1234,lambda:True)
            dispatch.assert_not_called()
            api.SetKeyboardState.assert_not_called()
            self.assertEqual([c.args[-1] for c in api.AttachThreadInput.call_args_list],[True,False])

    def test_original_copy_still_uses_control(self):
        from unittest.mock import Mock
        api=Mock()
        with patch.object(outbox,"_user",api), \
             patch.object(outbox.win32process,"GetWindowThreadProcessId",return_value=(55,1234)), \
             patch.object(outbox,"dispatch") as dispatch:
            outbox._directed_key(404,1234,lambda:True,"C")
            self.assertEqual([e.args[2] for e in dispatch.call_args_list],[67,67])
            self.assertEqual([c.args[0][17] for c in api.SetKeyboardState.call_args_list],[128,0])
