import unittest,threading,socket,http.client,tempfile,json,contextlib
from app import Server,Console

class Startup(unittest.TestCase):
    def test_idle_connections(self):
        with tempfile.TemporaryDirectory() as tmp:
            c=Console(tmp)
            server=Server(('127.0.0.1',0),c)
            th=threading.Thread(target=server.serve_forever)
            th.start()
            try:
                with contextlib.ExitStack() as stack:
                    for _ in range(8):
                        stack.enter_context(socket.create_connection(server.server_address,timeout=2))
                    for path in ('/','/ui.js','/style.css','/api/state'):
                        client=http.client.HTTPConnection(*server.server_address,timeout=2)
                        client.request('GET',path)
                        response=client.getresponse()
                        self.assertEqual(response.status,200)
                        body=response.read()
                        if path=='/api/state':self.assertTrue(json.loads(body)['state']['stopped'])
                        client.close()
            finally:
                server.shutdown()
                th.join()
                server.server_close()
                c.engine.db.close()
