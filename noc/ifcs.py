"""
=========================================================================
ifcs.py
=========================================================================
Two-VC credit interfaces for the local control ring.
en transfers one packet; yum[vc] returns one slot in that VC's input queue.
These interfaces contain wires only, with no packet storage or counters.
"""

from pymtl3 import *


class CreditRecvIfcRTL(Interface):

  def construct(s, PacketType):
    s.en = InPort()
    s.msg = InPort(PacketType)
    s.yum = [OutPort() for _ in range(2)]

  def __str__(s):
    return f"{s.msg if s.en else '.'}:{''.join('$' if credit else '.' for credit in s.yum)}"


class CreditSendIfcRTL(Interface):

  def construct(s, PacketType):
    s.en = OutPort()
    s.msg = OutPort(PacketType)
    s.yum = [InPort() for _ in range(2)]

  def __str__(s):
    return f"{s.msg if s.en else '.'}:{''.join('$' if credit else '.' for credit in s.yum)}"
