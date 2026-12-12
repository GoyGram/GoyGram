import unittest

from goygram import errors


class RPCErrorRegressions(unittest.TestCase):
    def test_exact_aliases_choose_specific_subclasses(self):
        for code, message, expected in (
            (403, "USER_BANNED_IN_CHANNEL", errors.UserBannedInChannelError),
            (400, "USER_BANNED", errors.UserBannedError),
            (401, "USER_DEACTIVATED", errors.UserBannedError),
            (400, "PHONE_CODE_EMPTY", errors.PhoneCodeInvalidError),
            (401, "SESSION_REVOKED", errors.AuthKeyUnregisteredError),
            (403, "CHANNEL_PUBLIC_GROUP_NA", errors.ChannelPrivateError),
            (400, "FILE_REFERENCE_INVALID", errors.FileReferenceExpiredError),
            (400, "MESSAGE_NOT_MODIFIED", errors.MessageNotModifiedError),
        ):
            with self.subTest(code=code, message=message):
                error = errors.rpc_error(code, message)
                self.assertIs(type(error), expected)
                self.assertEqual((error.code, error.message), (code, message))

    def test_known_parameterized_errors_and_flood_wait_fields(self):
        for message, expected in (
            ("PHONE_MIGRATE_4", errors.SeeOtherError),
            ("NETWORK_MIGRATE_4", errors.SeeOtherError),
            ("USER_MIGRATE_4", errors.SeeOtherError),
            ("FILE_MIGRATE_4", errors.SeeOtherError),
            ("STATS_MIGRATE_4", errors.SeeOtherError),
            ("FILE_PART_14_MISSING", errors.FilePartInvalidError),
            ("FILE_REFERENCE_0_EXPIRED", errors.FileReferenceExpiredError),
            ("FILE_REFERENCE_1_INVALID", errors.FileReferenceExpiredError),
            ("FILE_REFERENCE_9_EMPTY", errors.FileReferenceExpiredError),
        ):
            with self.subTest(message=message):
                self.assertIs(type(errors.rpc_error(400, message)), expected)
        wait = errors.rpc_error(420, "FLOOD_WAIT_23")
        self.assertIs(type(wait), errors.FloodWaitError)
        self.assertEqual(wait.seconds, 23)
        self.assertEqual(str(wait), "[420] FLOOD_WAIT_23")

    def test_substring_or_bogus_parameters_do_not_select_specific_errors(self):
        for message in ("NOT_USER_BANNED", "USER_BANNED_UNKNOWN", "FILE_MIGRATE_LATER", "X_FILE_MIGRATE_4", "FLOOD_WAIT_-1"):
            with self.subTest(message=message):
                self.assertIs(type(errors.rpc_error(400, message)), errors.BadRequestError)
        self.assertIs(type(errors.rpc_error(420, "FLOOD_WAIT_" + "9" * 5000)), errors.RPCError)

    def test_unknown_errors_keep_code_fallback_and_non_strings_are_safe(self):
        self.assertIs(type(errors.rpc_error(303, "UNKNOWN")), errors.SeeOtherError)
        self.assertIs(type(errors.rpc_error(401, "UNKNOWN")), errors.UnauthorizedError)
        self.assertIs(type(errors.rpc_error(403, "UNKNOWN")), errors.ForbiddenError)
        self.assertIs(type(errors.rpc_error(404, None)), errors.NotFoundError)
        self.assertEqual(errors.rpc_error(503, 42).message, "42")
        malformed = errors.rpc_error_from_dict({"error_code": {"broken": True}})
        self.assertIs(type(malformed), errors.InternalServerError)
        self.assertEqual(malformed.code, 500)
