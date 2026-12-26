# hey claude wake word: smoke ok (check failed, as expected at this size)

smoke run, finished 2026-09-29 12:14, 0.1 h

log C:\Users\Its4a\wake-train\smoke\train.log
config C:\Users\Its4a\wake-train\smoke\hey_claude.yaml

Windows-voice check: fired on 0% of wake phrases, 0 false fires on 16 other phrases.

| voice | text | wanted | fired | peak |
|---|---|---|---|---|
| Microsoft David Desktop | hey claude | yes | no | 0.08 |
| Microsoft David Desktop | hey claude, how is the sweep going | yes | no | 0.081 |
| Microsoft David Desktop | hey claude what time is it | yes | no | 0.08 |
| Microsoft David Desktop | hey cloud | no | no | 0.08 |
| Microsoft David Desktop | hey clyde | no | no | 0.08 |
| Microsoft David Desktop | I asked claude about it yesterday | no | no | 0.081 |
| Microsoft David Desktop | hey jarvis | no | no | 0.08 |
| Microsoft David Desktop | hey google | no | no | 0.08 |
| Microsoft David Desktop | so the steering vector changes the residual stream | no | no | 0.081 |
| Microsoft David Desktop | can you pass me the salt | no | no | 0.082 |
| Microsoft David Desktop | okay, clawed back | no | no | 0.08 |
| Microsoft Zira Desktop | hey claude | yes | no | 0.08 |
| Microsoft Zira Desktop | hey claude, how is the sweep going | yes | no | 0.081 |
| Microsoft Zira Desktop | hey claude what time is it | yes | no | 0.08 |
| Microsoft Zira Desktop | hey cloud | no | no | 0.08 |
| Microsoft Zira Desktop | hey clyde | no | no | 0.08 |
| Microsoft Zira Desktop | I asked claude about it yesterday | no | no | 0.081 |
| Microsoft Zira Desktop | hey jarvis | no | no | 0.08 |
| Microsoft Zira Desktop | hey google | no | no | 0.08 |
| Microsoft Zira Desktop | so the steering vector changes the residual stream | no | no | 0.08 |
| Microsoft Zira Desktop | can you pass me the salt | no | no | 0.083 |
| Microsoft Zira Desktop | okay, clawed back | no | no | 0.08 |

Training's own validation numbers (recall, false positives per hour on ~11 h of speech and noise) are in the log's last lines.
