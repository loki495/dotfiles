---
description: End Sessioneer's away state and show the digest of what happened while Andres was away.
disable-model-invocation: true
---

End Sessioneer's away state and show what happened during the absence.

**Arguments:** none (anything given is ignored)

1. Run `sessioneer --back` and show its output verbatim. When Andres was not away it prints `Not away` and the digest of the last absence or the last 24 hours, and exits 1; show that output the same way.
2. Stop. Do not answer any question in the digest, act on any session, or take any other step on Andres's behalf; he reads the digest and decides.
