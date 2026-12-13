"""Local host integration. Run tick from one worker per registered agent."""
import json
import re
from urllib.request import Request, build_opener, ProxyHandler, HTTPRedirectHandler


class _LocalOnly(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


class ModelAdapter:
    """snapshot returns models,current,sessions. apply(sid,previous,target) must compare before writing."""
    def __init__(self, agent, port, token, snapshot, apply):
        if not re.fullmatch(r"[a-z][a-z0-9_-]{1,31}",agent):
            raise ValueError("invalid agent")
        self.base=f"http://127.0.0.1:{int(port)}/api/mesh/{agent}/"
        self.headers={"Authorization":"Bearer "+token,"Content-Type":"application/json","X-Mesh-Models":"separate"}
        self.snapshot=snapshot
        self.apply=apply
        self.client=build_opener(ProxyHandler({}),_LocalOnly())

    def request(self,path,data=None):
        body=None if data is None else json.dumps(data).encode()
        req=Request(self.base+path,body,self.headers)
        with self.client.open(req,timeout=4) as response:
            return json.load(response)

    def tick(self):
        state=self.snapshot()
        self.request("models",state)
        command=self.request("modelpoll").get("model_change")
        if not command:
            return False
        sid=command["sid"]
        old=state["sessions"].get(sid) if sid else state.get("current")
        try:
            if old==command["previous"]:
                self.apply(sid,old,command["target"])
        finally:
            self.request("models",{**self.snapshot(),"ack":command["id"]})
        return True


    @classmethod
    def from_acp(cls, agent, port, token, session):
        """One explicitly selected ACP session per agent. Forward config notifications to session."""
        def snapshot():
            result=session.sync()
            return {**result,"dynamic":True,"sessions":{session.sid:result["current"]}}

        def apply(sid,previous,target):
            if sid and sid!=session.sid:
                return
            field="model" if previous["model"]!=target["model"] else "effort"
            session.sync({"previous":previous,"field":field,"value":target[field]})
        return cls(agent,port,token,snapshot,apply)

    def deliver(self, open_session, respond):
        """Opt-in conversation transport. respond(sid,message,emit) returns final text."""
        if getattr(self,"_reply",None):
            self.request("reply",self._reply)
            self._reply=None
            return True
        inbox=self.request("poll")
        for msg in inbox["messages"]:
            tid=msg["thread_id"]
            base={"thread_id":tid,"message_id":msg["message_id"]}
            claim=self.request("claim",base)["claim_id"]
            if not claim:
                continue
            base["claim_id"]=claim
            try:
                binding=inbox["peer_sessions"].get(tid)
                sid=binding["native_session_id"] if binding else open_session(msg)
                self.request("bind",{**base,"native_session_id":sid})
            except Exception:
                self.request("fail",{**base,"error":"Host session unavailable"})
                raise
            self.request("ack",base)
            ref={"thread_id":tid,"session_id":sid,"in_reply_to":msg["message_id"]}
            def emit(text):
                self.request("stream",{**ref,"body":text,"mode":"replace"})
            try:
                body=respond(sid,msg,emit)
                if not isinstance(body,str) or not body.strip():
                    raise ValueError("Empty host reply")
                self._reply={**ref,"body":body}
            except Exception:
                self._reply={**ref,"body":"Host generation failed","failed":True}
                raise
            finally:
                self.request("reply",self._reply)
                self._reply=None
            return True
        return False

    def guidance(self, thread, sid, text):
        return self.request("guidance",{"thread_id":thread,"session_id":sid,"user_instruction":text})
