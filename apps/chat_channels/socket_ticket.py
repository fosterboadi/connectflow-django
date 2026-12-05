from django.core import signing

PREFIX = 'cf-chat.'
SALT = 'connectflow.chat.websocket'
MAX_AGE_SECONDS = 30


def issue_ticket(user, channel):
    ticket = signing.dumps({'user': str(user.pk), 'channel': str(channel.pk)}, salt=SALT)
    return PREFIX + ticket.replace(':', '.')


def ticket_user_id(protocol, channel_id):
    try:
        ticket = signing.loads(protocol[len(PREFIX):].replace('.', ':'), salt=SALT, max_age=MAX_AGE_SECONDS)
    except signing.BadSignature:
        return None
    return ticket['user'] if ticket['channel'] == str(channel_id) else None
