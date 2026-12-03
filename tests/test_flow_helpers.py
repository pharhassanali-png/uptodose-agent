"""Fake Telegram used by test_generator.py."""
import agent


class FakeTG(agent.Telegram):
    def __init__(self):
        self.token, self.chat, self.sent, self.updates, self.n = "t", "42", [], [], 100

    def call(self, method, files=None, **p):
        self.sent.append((method, p))
        if method == "getUpdates":
            u, self.updates = self.updates, []
            return u
        if method == "getMe":
            return {"username": "fake_bot"}
        self.n += 1
        return {"message_id": self.n}

    def tap(self, data, user=42):
        self.updates.append({"update_id": len(self.sent) + 1, "callback_query": {
            "id": "cb", "from": {"id": user}, "data": data, "message": {"message_id": self.n}}})

    def message(self, text, reply_to=None, user=42):
        m = {"message_id": 900 + len(self.sent), "chat": {"id": user}, "text": text}
        if reply_to:
            m["reply_to_message"] = {"message_id": reply_to}
        self.updates.append({"update_id": len(self.sent) + 1, "message": m})
