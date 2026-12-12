from typing import Any, assert_type
from goygram import GoyGram
from goygram import telegram as tg
from goygram.core.fsm import FSMEngine


async def validate(app: GoyGram) -> None:
    assert_type(app.fsm, FSMEngine)
    assert_type(await app.get_me(), dict[str, Any] | None)
    assert_type(await app.getMe(), tg.BotFullInfo)
    assert_type(await app.send_message(chat_id=1, text="hi"), tg.Message)
    assert_type(await app.sendMessage(chat_id=1, text="hi"), tg.Message)
    assert_type(await app.forward_messages(chat_id=1, from_chat_id=2, message_ids=[3]), list[tg.MessageId])
    await app.bot_req("futureBotMethod", version_specific_field=1)
    assert_type(await app.mt_req(act="future.rpc", version_specific_field=1), Any)
    assert_type(await app.edit_message_text(inline_message_id="hi", text="hi"), tg.Message | bool)
    reply = await app.mt_upload_save_big_file_part(file_id=1, file_part=0, file_total_parts=1, bytes=b"")
    if reply["ok"] is True:
        assert_type(reply["result"], tg.boolFalse | tg.boolTrue)
    else:
        assert_type(reply["error"], str)
    camel_reply = await app.mt_upload_saveBigFilePart(file_id=1, file_part=0, file_total_parts=1, bytes=b"")
    if camel_reply["ok"] is True:
        assert_type(camel_reply["result"], tg.boolFalse | tg.boolTrue)
    else:
        assert_type(camel_reply["error"], str)
    await app.future_method(arg=1)
