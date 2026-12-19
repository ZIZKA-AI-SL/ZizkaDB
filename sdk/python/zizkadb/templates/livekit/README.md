# LiveKit voice agent template

A voice agent whose calls are recorded in ZizkaDB: transcript, tool calls and results.

```bash
cp .env.example .env    # LiveKit project and OpenAI key
pip install -r requirements.txt
python agent.py dev
```

Talk to it from the [LiveKit playground](https://agents-playground.livekit.io), then open
http://localhost:3001/dashboard/activity?agent=support-voice and choose **Sessions**.

A version with its own browser page: [examples/livekit-agent](https://github.com/ZIZKA-AI-SL/ZizkaDB/tree/main/examples/livekit-agent).
