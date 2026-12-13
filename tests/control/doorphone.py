"""One explicit call to extension 1002 on the bundled test PBX."""
import uuid
from call import PBX, receive, request, udp
from gateway_call import make_call


if __name__ == "__main__":
    with udp(6001) as caller:
        caller.settimeout(70)
        request(caller, "REGISTER", f"sip:{PBX}", f"<sip:1001@{PBX}>", uuid.uuid4().hex)
        receive(caller, "SIP/2.0 200")
        print("Calling 1002. Hang up to finish before the 30-second timer.")
        make_call(caller, "doorphone")
