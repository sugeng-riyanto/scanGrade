# Rapat umum ScanMeet dengan orang tua

Status: release-dark scheduling and lobby at `/scanmeet/events`. The route requires
both `SCANMEET_PUBLIC_EVENTS_ENABLED` and an explicit
`SCANMEET_PUBLIC_EVENT_NPSNS` allowlist. It issues no media tickets and does not
provision guest accounts. Leave disabled until those separate gates are complete.
The ordinary private pilot remains school-scoped.

- A Super Admin chooses one sponsoring school. A school admin can schedule only
  for their active school. Teachers use class or staff meetings; pupils cannot
  create events.
- An external participant signs into their own account, opens the event link,
  requests admission, and waits for the host. The link is a locator, not proof of
  membership or approval. No anonymous or searchable public event list.
- An admitted parent can speak and use a camera when they turn those devices on.
  They start muted with the camera off. They cannot share a screen, moderate,
  end the meeting, or receive access to classroom, student, grade or exam data.
- A parent without a ScanGrade account needs a distinct, email-verified
  meeting-only account, with no student or staff grants and no school data links.
  Never use student accounts as parent accounts or ask for a child's credentials.
- Rollout needs a separate default-off event gate with explicit school allowlist,
  provider caps and room cleanup; it must never use the private pilot entitlement.
  Exercise guest provisioning, login, host approval, cross-room rejection,
  moderation, and provider closure with synthetic data before considering any
  real account or public link. No invitation is sent or published by this policy.
