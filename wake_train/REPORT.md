# hey claude wake word: candidate

full run, finished 2026-09-29 19:43, 7.5 h

log C:\Users\Its4a\wake-train\run\train.log
config C:\Users\Its4a\wake-train\run\hey_claude.yaml

Windows-voice check: fired on 100% of wake phrases, 4 false fires on 16 other phrases.

| voice | text | wanted | fired | peak |
|---|---|---|---|---|
| Microsoft David Desktop | hey claude | yes | yes | 0.975 |
| Microsoft David Desktop | hey claude, how is the sweep going | yes | yes | 0.975 |
| Microsoft David Desktop | hey claude what time is it | yes | yes | 0.975 |
| Microsoft David Desktop | hey cloud | no | yes | 0.969 |
| Microsoft David Desktop | hey clyde | no | yes | 0.975 |
| Microsoft David Desktop | I asked claude about it yesterday | no | no | 0.001 |
| Microsoft David Desktop | hey jarvis | no | no | 0.001 |
| Microsoft David Desktop | hey google | no | no | 0.001 |
| Microsoft David Desktop | so the steering vector changes the residual stream | no | no | 0.001 |
| Microsoft David Desktop | can you pass me the salt | no | no | 0.001 |
| Microsoft David Desktop | okay, clawed back | no | no | 0.001 |
| Microsoft Zira Desktop | hey claude | yes | yes | 0.977 |
| Microsoft Zira Desktop | hey claude, how is the sweep going | yes | yes | 0.977 |
| Microsoft Zira Desktop | hey claude what time is it | yes | yes | 0.974 |
| Microsoft Zira Desktop | hey cloud | no | yes | 0.936 |
| Microsoft Zira Desktop | hey clyde | no | yes | 0.971 |
| Microsoft Zira Desktop | I asked claude about it yesterday | no | no | 0.001 |
| Microsoft Zira Desktop | hey jarvis | no | no | 0.001 |
| Microsoft Zira Desktop | hey google | no | no | 0.002 |
| Microsoft Zira Desktop | so the steering vector changes the residual stream | no | no | 0.001 |
| Microsoft Zira Desktop | can you pass me the salt | no | no | 0.001 |
| Microsoft Zira Desktop | okay, clawed back | no | no | 0.001 |

Training's own validation numbers (recall, false positives per hour on ~11 h of speech and noise) are in the log's last lines.
