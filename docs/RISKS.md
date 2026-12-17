# Teams and Capture rollout risks

- Organizational consent and transcription availability vary. Verify with a permitted test meeting before scheduling real classes.
- Transcript creation can be delayed. Review draft assignments, especially rescheduled lessons. Separate transcription starts may produce multiple drafts.
- Audio capture records all sounds from the selected tab. The microphone operates independently of Teams mute. Require informed permission and discard the recorder copy after transfer.
- The configured LLM receives lesson text. Review privacy requirements before linking a group. Disable any external tracing that would export student data.
- The local worker and per-process locks assume a single server process. Use durable job ownership and shared rate limiting before horizontal scaling.
- Validate the recorder in installed Chrome and evaluate bilingual accuracy using consented examples. A synthetic test is insufficient to establish transcription quality.
