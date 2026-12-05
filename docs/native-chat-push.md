# Native chat push

The Django API registers authenticated Expo push tokens. New chat messages queue
deliveries for eligible devices. The queue checks current channel access and
notification preferences before sending. Alerts on the lock screen use generic text.

1. Apply the Django migration.
2. Configure Expo native push credentials for each platform being tested. Build and
   install the Expo app on physical devices. The Vercel web build has no push enrollment.
3. Run `python manage.py process_chat_push` repeatedly on a scheduler or worker with
   the same database and settings as Django. Each run processes up to 100 due records,
   including Expo receipts. Use an interval appropriate for the desired alert latency.
4. Set `CONNECTFLOW_CHAT_PUSH_ENABLED=True` on the API and queue runner. If Expo push
   security is enabled, set `EXPO_PUSH_ACCESS_TOKEN` on the runner.
5. Enable chat alerts in mobile Settings. Using a second account, send a test
   message while the receiving phone is locked and connected. Repeat with the app
   in the foreground, the channel muted, and the receiving account signed out.
   Check Expo receipts if the alert fails to arrive.

The repository does not provision a scheduler or worker. The feature flag defaults
to false. A successful Expo receipt indicates provider acceptance. Verify visible
alerts on physical devices before rolling out.
