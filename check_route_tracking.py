"""Private in-process HTTP dashboard, generated camera coordinates, simulated motor."""
import threading,time,json
from urllib.request import Request,urlopen
from http.server import ThreadingHTTPServer
import web_dashboard as web
from live_rail import LiveRail
from track_live import Track
from route_drive import RouteDrive
from hardware.vehicle_adapter import DryRunMotor

def main():
    web.RAIL=LiveRail()
    web.TRACK=Track()
    server=ThreadingHTTPServer(('127.0.0.1',0),web.Handler)
    threading.Thread(target=server.serve_forever,daemon=True).start()
    url='http://127.0.0.1:'+str(server.server_port)
    def post(**d):
        r=Request(url+'/api/track',json.dumps(d).encode(),{'Content-Type':'application/json','X-MobiLink-Track':'1'})
        with urlopen(r,timeout=1) as f:return json.load(f)
    motor=DryRunMotor()
    route=RouteDrive(url,'OBU_1',20,motor)
    try:
        for path in ('/pista/','/pista/track_vision.js'):
            with urlopen(url+path) as f:assert f.status==200
        post(action='profile',car='OBU_1',duty=20,runs=[dict(distance=1,seconds=2,coast=.07)]*3)
        post(action='start',selected='OBU_1',session='local-test')
        def frame(x):
            post(action='frame',session='local-test',captured_ms=time.time()*1000,
                 cars={'OBU_1':{'s':x,'offset':0.01}})
        for _ in range(6):
            frame(0)
            time.sleep(.068)
        assert route.start()=='ROUTE_RUNNING',route.state
        started=time.monotonic()
        while not route.stopped.is_set() and time.monotonic()-started<12:
            frame((time.monotonic()-started)*.5)
            time.sleep(.063)
        assert route.state=='ROUTE_CUTOFF',route.state
        assert motor.commands==[('f',20),('s',0)],motor.commands
        print('HTTP, track measurements, local route monitoring and simulated cutoff PASS')
    finally:
        route.stop()
        server.shutdown()
        server.server_close()
if __name__=='__main__':main()
