import json
from channels.generic.websocket import AsyncWebsocketConsumer
from channels.db import database_sync_to_async
from django.utils import timezone
from .models import Channel, Message
from .socket_ticket import PREFIX, ticket_user_id
from django.contrib.auth import get_user_model

User = get_user_model()

class ChatConsumer(AsyncWebsocketConsumer):
    async def connect(self):
        self.channel_id = self.scope['url_route']['kwargs']['channel_id']
        protocol = next((value for value in self.scope.get('subprotocols', []) if value.startswith(PREFIX)), None)
        self.ticket_authenticated = protocol is not None
        self.user = self.scope["user"]
        if protocol:
            user_id = ticket_user_id(protocol, self.channel_id)
            self.user = await self.get_socket_user(user_id) if user_id else None

        if not self.user or not self.user.is_authenticated:
            await self.close()
            return

        # Check if user has access to channel
        if not await self.check_channel_access():
            await self.close()
            return

        self.room_group_name = f'chat_{self.channel_id}'
        # Join room group
        await self.channel_layer.group_add(
            self.room_group_name,
            self.channel_name
        )

        await self.accept(subprotocol=protocol)

        # Update user status to ONLINE
        await self.update_user_status('ONLINE')
        
        # Broadcast presence
        await self.channel_layer.group_send(
            self.room_group_name,
            {
                'type': 'user_status_change',
                'user_id': self.user.id,
                'status': 'ONLINE'
            }
        )

    async def disconnect(self, close_code):
        # Leave room group
        if hasattr(self, 'room_group_name'):
            await self.channel_layer.group_discard(
                self.room_group_name,
                self.channel_name
            )

            # Update user status to OFFLINE
            await self.update_user_status('OFFLINE')
            
            # Broadcast presence
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'user_status_change',
                    'user_id': self.user.id,
                    'status': 'OFFLINE'
                }
            )

    async def receive(self, text_data):
        try:
            data = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({
                'type': 'error',
                'message': 'Invalid message format'
            }))
            return
        
        if not isinstance(data, dict):
            return
        message_type = data.get('type', 'chat_message')
        if self.ticket_authenticated and message_type != 'typing':
            return

        if message_type == 'chat_message':
            message_id = data.get('message_id')
            content = data.get('message', '')
            voice_url = data.get('voice_message_url')
            attachments = data.get('attachments', [])
            parent_id = data.get('parent_message_id')
            
            # Validate message content
            if not content and not voice_url and not attachments:
                await self.send(text_data=json.dumps({
                    'type': 'error',
                    'message': 'Message cannot be empty'
                }))
                return
            
            # Get org name safely
            org_name = await self.get_user_org_name()

            # Prepare common broadcast data
            broadcast_data = {
                'type': 'chat_message',
                'message': content,
                'message_type': data.get('message_type', 'TEXT'),
                'status': 'SENT',
                'sender_id': self.user.id,
                'sender_name': self.user.get_full_name(),
                'sender_organization': org_name,
                'sender_avatar': self.user.avatar.url if self.user.avatar else None,
                'timestamp': data.get('timestamp', timezone.now().strftime('%b %d, %I:%M %p')),
                'voice_message_url': voice_url,
                'voice_duration': data.get('voice_duration'),
                'attachments': attachments,
                'parent_message_id': parent_id,
                'parent_details': None
            }

            if message_id:
                # Message already exists (e.g. voice/file upload via AJAX)
                broadcast_data['message_id'] = message_id
                # Fetch parent details if it exists
                if parent_id:
                    broadcast_data['parent_details'] = await self.get_message_summary(parent_id)
                
                # Update status if needed
                await self.update_message_type_status(message_id, broadcast_data['message_type'], 'SENT')
                
                await self.channel_layer.group_send(self.room_group_name, broadcast_data)
            elif content or voice_url:
                # New message to save
                msg_type = broadcast_data['message_type']
                saved_message = await self.save_message(content, parent_id, msg_type)
                broadcast_data['message_id'] = str(saved_message.id)
                broadcast_data['timestamp'] = saved_message.created_at.strftime('%b %d, %I:%M %p')
                if parent_id:
                    broadcast_data['parent_details'] = await self.get_message_summary(parent_id)
                
                # Trigger notifications
                await self.trigger_notifications(saved_message)
                
                # Send to room
                await self.channel_layer.group_send(self.room_group_name, broadcast_data)

        elif message_type == 'message_edit':
            message_id = data.get('message_id')
            content = data.get('message')
            if message_id and content:
                # Update message in database
                success = await self.edit_message(message_id, content)
                if success:
                    # Send updated message to room group
                    await self.channel_layer.group_send(
                        self.room_group_name,
                        {
                            'type': 'message_update',
                            'message_id': message_id,
                            'message': content
                        }
                    )
        elif message_type == 'message_delete':
            message_id = data.get('message_id')
            if message_id:
                success, deleted_at = await self.delete_message(message_id)
                if success:
                    await self.channel_layer.group_send(
                        self.room_group_name,
                        {
                            'type': 'message_deleted',
                            'message_id': message_id,
                            'deleted_at': deleted_at.isoformat() if deleted_at else None,
                            'deleted_by': self.user.id
                        }
                    )
        elif message_type == 'message_read':
            message_id = data.get('message_id')
            if message_id:
                await self.mark_message_read(message_id)
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'message_read_receipt',
                        'message_id': message_id,
                        'user_id': self.user.id
                    }
                )
        elif message_type == 'message_reaction':
            message_id = data.get('message_id')
            emoji = data.get('emoji')
            if message_id and emoji:
                reaction_data = await self.toggle_reaction(message_id, emoji)
                await self.channel_layer.group_send(
                    self.room_group_name,
                    {
                        'type': 'message_reaction_update',
                        'message_id': message_id,
                        'reactions': reaction_data
                    }
                )
        elif message_type == 'typing':
            # Send typing indicator to room group (excluding the sender)
            await self.channel_layer.group_send(
                self.room_group_name,
                {
                    'type': 'user_typing',
                    'sender_id': self.user.id,
                    'sender_name': self.user.get_full_name(),
                    'is_typing': data.get('is_typing', False)
                }
            )
        elif message_type == 'forward_message':
            # Handle message forwarding
            message_id = data.get('message_id')
            target_channel = data.get('target_channel')
            content = data.get('content', '')
            
            if message_id and target_channel:
                forwarded_msg = await self.forward_message(message_id, target_channel, content)
                if forwarded_msg:
                    await self.send(text_data=json.dumps({
                        'type': 'forward_success',
                        'message': 'Message forwarded successfully'
                    }))

    async def chat_message(self, event):
        # Send message to WebSocket
        await self.send(text_data=json.dumps({
            'type': 'chat_message',
            'message': event.get('message', ''),
            'message_type': event.get('message_type', 'TEXT'),
            'status': event.get('status', 'SENT'),
            'sender_id': event['sender_id'],
            'sender_name': event['sender_name'],
            'sender_avatar': event['sender_avatar'],
            'message_id': event['message_id'],
            'timestamp': event['timestamp'],
            'voice_message_url': event.get('voice_message_url'),
            'voice_duration': event.get('voice_duration'),
            'attachments': event.get('attachments', []),
            'is_pinned': event.get('is_pinned', False),
            'is_starred': event.get('is_starred', False),
            'parent_details': event.get('parent_details')
        }))

    async def user_typing(self, event):
        # Send typing indicator to WebSocket (only if it's not the sender themselves)
        if event['sender_id'] != self.user.id:
            await self.send(text_data=json.dumps({
                'type': 'typing',
                'sender_id': event['sender_id'],
                'sender_name': event['sender_name'],
                'is_typing': event['is_typing']
            }))

    async def message_update(self, event):
        # Send message update to WebSocket
        await self.send(text_data=json.dumps({
            'type': 'message_update',
            'message_id': event['message_id'],
            'message': event['message']
        }))

    async def message_deleted(self, event):
        # Send message deletion to WebSocket
        await self.send(text_data=json.dumps({
            'type': 'message_delete',
            'message_id': event['message_id'],
            'deleted_at': event.get('deleted_at'),
            'deleted_by': event.get('deleted_by')
        }))

    async def message_read_receipt(self, event):
        await self.send(text_data=json.dumps({
            'type': 'read_receipt',
            'message_id': event['message_id'],
            'user_id': event['user_id']
        }))

    async def message_reaction_update(self, event):
        await self.send(text_data=json.dumps({
            'type': 'reaction_update',
            'message_id': event['message_id'],
            'reactions': event['reactions']
        }))

    async def message_pinned(self, event):
        await self.send(text_data=json.dumps({
            'type': 'message_pinned',
            'message_id': event['message_id'],
            'is_pinned': True
        }))

    async def message_unpinned(self, event):
        await self.send(text_data=json.dumps({
            'type': 'message_unpinned',
            'message_id': event['message_id'],
            'is_pinned': False
        }))

    async def user_status_change(self, event):
        # Send status change to WebSocket
        await self.send(text_data=json.dumps({
            'type': 'presence',
            'user_id': event['user_id'],
            'status': event['status']
        }))

    async def trigger_notifications(self, message):
        """Logic to determine who needs a notification for this new message."""
        from apps.accounts.models import Notification, User
        from django.urls import reverse
        import re
        
        channel = await database_sync_to_async(lambda: message.channel)()
        channel_type = await database_sync_to_async(lambda: channel.channel_type)()
        channel_url = reverse('chat_channels:channel_detail', kwargs={'pk': str(channel.id)})
        
        # 1. Handle Mentions (@username)
        mentions = re.findall(r'@(\w+)', message.content)
        recipient_ids = set() # Track who we've notified to avoid duplicates
        
        if mentions:
            for username in set(mentions):
                try:
                    recipient = await database_sync_to_async(User.objects.get)(username=username)
                    if recipient.id != self.user.id:
                        notification = await database_sync_to_async(Notification.notify)(
                            recipient=recipient,
                            sender=self.user,
                            title=f"Mentioned in #{channel.name}",
                            content=f"{self.user.get_full_name()} mentioned you: {message.content[:50]}...",
                            notification_type='MENTION',
                            link=channel_url
                        )
                        await self.broadcast_notification(recipient.id, notification)
                        recipient_ids.add(recipient.id)
                except User.DoesNotExist:
                    continue
                except Exception: # nosec
                    # Log unexpected errors if needed, but continue to next mention
                    continue
        
        # 2. Handle Replies (Notify original sender)
        parent = await database_sync_to_async(lambda: message.parent_message)()
        if parent:
            parent_sender = await database_sync_to_async(lambda: parent.sender)()
            if parent_sender.id != self.user.id and parent_sender.id not in recipient_ids:
                notification = await database_sync_to_async(Notification.notify)(
                    recipient=parent_sender,
                    sender=self.user,
                    title=f"New reply in #{channel.name}",
                    content=f"{self.user.get_full_name()} replied to your message: {message.content[:50]}...",
                    notification_type='MESSAGE',
                    link=channel_url
                )
                await self.broadcast_notification(parent_sender.id, notification)
                recipient_ids.add(parent_sender.id)

        # 3. Handle Direct Messages (Notify the other person if not already notified)
        if channel_type == 'DIRECT':
            other_members = await database_sync_to_async(
                lambda: list(channel.members.exclude(id=self.user.id))
            )()
            
            for recipient in other_members:
                if recipient.id not in recipient_ids:
                    notification = await database_sync_to_async(Notification.notify)(
                        recipient=recipient,
                        sender=self.user,
                        title=f"New message from {self.user.get_full_name()}",
                        content=message.content[:100],
                        notification_type='MESSAGE',
                        link=channel_url
                    )
                    await self.broadcast_notification(recipient.id, notification)

    async def broadcast_notification(self, recipient_id, notification):
        """Send a notification message to a specific user's notification group."""
        await self.channel_layer.group_send(
            f"notifications_{recipient_id}",
            {
                'type': 'send_notification',
                'id': str(notification.id),
                'title': notification.title,
                'content': notification.content,
                'notification_type': notification.notification_type,
                'link': notification.link,
                'created_at': "Just now"
            }
        )

    @database_sync_to_async
    def get_user_org_name(self):
        if self.user.organization:
            return self.user.organization.name
        return None

    @database_sync_to_async
    def get_socket_user(self, user_id):
        return User.objects.filter(pk=user_id, is_active=True).first()

    @database_sync_to_async
    def check_channel_access(self):
        try:
            channel = Channel.objects.get(id=self.channel_id)
            return channel.can_user_view(self.user)
        except Channel.DoesNotExist:
            return False

    @database_sync_to_async
    def get_message_summary(self, message_id):
        try:
            msg = Message.all_objects.get(id=message_id)
            return {
                'id': str(msg.id),
                'sender_name': msg.sender.get_full_name() or msg.sender.username,
                'content': msg.content[:100] if not msg.is_deleted else 'This message was deleted.'
            }
        except Message.DoesNotExist:
            return None

    @database_sync_to_async
    def save_message(self, content, parent_id=None, message_type='TEXT'):
        channel = Channel.objects.get(id=self.channel_id)
        parent = None
        if parent_id:
            try:
                parent = Message.objects.get(id=parent_id, channel=channel)
            except Message.DoesNotExist:
                pass
        
        # Auto-detect emoji-only messages if type is TEXT
        if message_type == 'TEXT' and content:
            import re
            emoji_pattern = re.compile(
                "["
                "\U0001F600-\U0001F64F"  # emoticons
                "\U0001F300-\U0001F5FF"  # symbols & pictographs
                "\U0001F680-\U0001F6FF"  # transport & map symbols
                "\U0001F1E0-\U0001F1FF"  # flags (iOS)
                "\U00002702-\U000027B0"  # dingbats
                "\U000024C2-\U0001F251"
                "\U0001F900-\U0001F9FF"  # supplemental symbols
                "\U0001FA00-\U0001FA6F"  # extended symbols
                "\U00002600-\U000026FF"  # miscellaneous symbols
                "\U00002700-\U000027BF"  # dingbats
                "\U0001F191-\U0001F19A"  # enclosed characters
                "]+", 
                flags=re.UNICODE
            )
            text_without_emoji = emoji_pattern.sub('', content.strip()).strip()
            has_emojis = bool(emoji_pattern.search(content))
            
            # If only emojis and no other text, mark as EMOJI type
            if has_emojis and not text_without_emoji:
                message_type = 'EMOJI'
                
        return Message.objects.create(
            channel=channel,
            sender=self.user,
            content=content,
            parent_message=parent,
            message_type=message_type
        )

    @database_sync_to_async
    def update_message_type_status(self, message_id, message_type, status):
        try:
            Message.objects.filter(id=message_id).update(
                message_type=message_type,
                status=status
            )
            return True
        except Exception:
            return False

    @database_sync_to_async
    def edit_message(self, message_id, content):
        from django.utils import timezone
        try:
            message = Message.objects.get(id=message_id, sender=self.user)
            
            # Cannot edit deleted messages or certain types
            if message.is_deleted or message.message_type in ['VOICE', 'SYSTEM']:
                return False
            
            if not content or not content.strip():
                return False
            
            message.content = content.strip()
            message.is_edited = True
            message.last_edited_at = timezone.now()
            message.edited_by = self.user
            message.save()
            return True
        except Message.DoesNotExist:
            return False

    @database_sync_to_async
    def delete_message(self, message_id):
        try:
            # Allow sender or admin to delete
            message = Message.objects.get(id=message_id)
            if message.sender == self.user or self.user.is_admin:
                message.soft_delete(user=self.user) # Uses the soft delete implemented in models.py
                return True, message.deleted_at
            return False, None
        except Message.DoesNotExist:
            return False, None

    @database_sync_to_async
    def mark_message_read(self, message_id):
        from .models import MessageReadReceipt
        try:
            message = Message.objects.get(id=message_id, channel_id=self.channel_id)
            MessageReadReceipt.objects.get_or_create(
                message=message,
                user=self.user
            )
            if message.sender_id != self.user.id:
                Message.objects.filter(
                    id=message.id,
                    status__in=[Message.MessageStatus.SENDING, Message.MessageStatus.SENT,
                                Message.MessageStatus.DELIVERED],
                ).update(status=Message.MessageStatus.READ)
            return True
        except Message.DoesNotExist:
            return False

    @database_sync_to_async
    def forward_message(self, message_id, target_channel_id, content):
        """Forward a message to another channel"""
        try:
            # Get the original message
            original_message = Message.objects.get(id=message_id)
            
            # Get the target channel
            target_channel = Channel.objects.get(id=target_channel_id)
            
            # Check if user has access to target channel
            if not target_channel.members.filter(id=self.user.id).exists():
                return None
            
            # Create forwarded message
            forwarded_message = Message.objects.create(
                channel=target_channel,
                sender=self.user,
                content=content or original_message.content,
                message_type=original_message.message_type,
                forwarded_from=original_message
            )
            
            return {
                'id': str(forwarded_message.id),
                'channel': str(target_channel.id),
                'channel_name': target_channel.name
            }
        except (Message.DoesNotExist, Channel.DoesNotExist):
            return None

    @database_sync_to_async
    def toggle_reaction(self, message_id, emoji):
        from .models import MessageReaction
        try:
            message = Message.objects.get(id=message_id, channel_id=self.channel_id)
            reaction, created = MessageReaction.objects.get_or_create(
                message=message,
                user=self.user,
                emoji=emoji
            )
            if not created:
                reaction.delete()
            
            # Return fresh summary
            return message.reaction_summary
        except Message.DoesNotExist:
            return {}

    @database_sync_to_async
    def update_user_status(self, status):
        User.objects.filter(id=self.user.id).update(status=status, last_seen=timezone.now())
