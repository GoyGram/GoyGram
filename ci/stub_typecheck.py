from typing import assert_type
from goygram import GoyGram
from goygram import telegram as tg
from goygram.core.fsm import FSMEngine

async def validate(app: GoyGram) -> None:
    assert_type(app.fsm, FSMEngine)
    assert_type(await app.getMe(), tg.BotFullInfo)
    assert_type(await app.send_message(chat_id=1, text="hi"), tg.Message)
    assert_type(await app.bot_req("forwardMessages", chat_id=1, from_chat_id=2, message_ids=[3]), list[tg.MessageId])
    assert_type(await app.editMessageText(inline_message_id="hi", text="hi"), tg.Message | bool)
    reply = await app.mt_upload_save_big_file_part(file_id=1, file_part=0, file_total_parts=1, bytes=b"")
    if reply["ok"] is True:
        assert_type(reply["result"], tg.boolFalse | tg.boolTrue)
    else:
        assert_type(reply["error"], str)
    await app.future_method(arg=1)
