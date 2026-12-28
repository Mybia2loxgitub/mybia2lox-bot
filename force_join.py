async def check_membership(user_id, context):
    try:
        member = await context.bot.get_chat_member(
            chat_id=CHANNEL_USERNAME,
            user_id=user_id
        )
        return member.status in ("creator", "administrator", "member") or (
            member.status == "restricted" and member.is_member
        )
    except Exception:
        log.exception("Membership check failed")
        return None


async def show_join_message(update, edit=False):
    keyboard = [
        [InlineKeyboardButton("عضویت در Bia2Lox", url=CHANNEL_LINK)],
        [InlineKeyboardButton("بررسی عضویت", callback_data="check_membership")]
    ]
    text = (
        "سلام! 🎵 برای استفاده از ربات ابتدا عضو کانال Bia2Lox شو.\n"
        "بعد از عضویت، دکمه بررسی عضویت را بزن."
    )
    markup = InlineKeyboardMarkup(keyboard)

    if edit:
        await update.callback_query.edit_message_text(text, reply_markup=markup)
    else:
        await update.message.reply_text(text, reply_markup=markup)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    result = await check_membership(update.effective_user.id, context)

    if result is None:
        await update.message.reply_text("خطا در بررسی عضویت. کمی بعد دوباره تلاش کن.")
        return

    if not result:
        await show_join_message(update)
        return

    if is_admin(update):
        await update.message.reply_text(
            "سلام مدیر عزیز! 🎵 عضویت شما تأیید شد. فایل صوتی را بفرست."
        )
    else:
        await update.message.reply_text(
            "عضویت شما تأیید شد! 🎉 به Bia2Lox خوش آمدی."
        )


async def check_membership_button(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    await query.answer()

    result = await check_membership(query.from_user.id, context)

    if result is None:
        await query.message.reply_text("خطا در بررسی عضویت. دوباره تلاش کن.")
    elif not result:
        await show_join_message(update, edit=True)
    else:
        await query.edit_message_text(
            "عضویت شما در Bia2Lox تأیید شد! 🎉 به ربات خوش آمدی."
        )
