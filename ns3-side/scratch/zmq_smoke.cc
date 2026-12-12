/* Faz 2.0: ns-3 programının libzmq'ya bağlanabildiğini ve DEALER soketi açabildiğini doğrular. */
#include "ns3/core-module.h"
#include <zmq.h>
#include <iostream>

using namespace ns3;

int
main (int argc, char *argv[])
{
  int a, b, c;
  zmq_version (&a, &b, &c);
  void *ctx = zmq_ctx_new ();
  void *s = zmq_socket (ctx, ZMQ_DEALER);
  std::cout << "ZMQ_SMOKE libzmq=" << a << "." << b << "." << c << " dealer=" << (s ? "ok" : "fail")
            << " ns3_now=" << Simulator::Now ().GetMicroSeconds () << "us" << std::endl;
  zmq_close (s);
  zmq_ctx_term (ctx);
  return s ? 0 : 1;
}
