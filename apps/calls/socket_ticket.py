from django.core import signing

PREFIX = 'cf-call.'
SALT = 'connectflow.call.websocket'


def issue_ticket(user, call):
    token = signing.dumps({'user': str(user.pk), 'call': str(call.pk)}, salt=SALT)
    return PREFIX + token.replace(':', '.')


def ticket_user_id(protocol, call_id):
    try:
        ticket = signing.loads(protocol[len(PREFIX):].replace('.', ':'), salt=SALT, max_age=30)
    except signing.BadSignature:
        return None
    return ticket['user'] if ticket['call'] == str(call_id) else None
