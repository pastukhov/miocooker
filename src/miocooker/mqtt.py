# SPDX-FileCopyrightText: 2026 Artem Pastukhov
# SPDX-License-Identifier: GPL-3.0-only
"""One MQTT connection with its own Last Will for the cooker bridge."""

import asyncio
import json
import logging
from time import monotonic
from uuid import uuid4

import paho.mqtt.client as mqtt

LOG = logging.getLogger(__name__)

MAX_COMMAND_BYTES = 4096


class PublishError(Exception):
  """The MQTT operation could not be acknowledged."""


class Broker:
  def __init__(self, config, topics, discovery_message=None, *, metrics):
    self.config = config
    self.topics = topics
    self.discovery_message = discovery_message
    self.metrics = metrics
    self.commands = asyncio.Queue(maxsize=16)
    self.client = mqtt.Client(
      mqtt.CallbackAPIVersion.VERSION2,
      client_id=f"miocooker-{uuid4().hex[:8]}",
      protocol=mqtt.MQTTv5,
    )
    self.client.on_connect = self._on_connect
    self.client.on_disconnect = self._on_disconnect
    self.client.on_connect_fail = self._on_connect_fail
    self.client.on_message = self._on_message
    self.client.on_subscribe = self._on_subscribe
    self.client.will_set(topics.status, '{"status":"offline"}', qos=1, retain=True)
    self.client.reconnect_delay_set(1, 30)
    self.client.max_queued_messages_set(32)
    if config.mqtt_username is not None:
      self.client.username_pw_set(config.mqtt_username, config.mqtt_password)
    if config.mqtt_tls:
      self.client.tls_set()

  def _on_connect(self, client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
      LOG.warning("MQTT connection rejected (%s)", reason_code)
      return
    client.subscribe(
      self.topics.command, options=mqtt.SubscribeOptions(qos=1, retainAsPublished=True, retainHandling=2),
    )
    if self.discovery_message is not None:
      self._queue(*self.discovery_message, label="Home Assistant discovery")
    self._queue(self.topics.status, '{"status":"online"}', label="online status")
    LOG.info("MQTT connected to %s", self.config.mqtt_host)

  def _queue(self, topic, payload, label):
    result = self.client.publish(topic, payload, qos=1, retain=True)
    if result.rc != mqtt.MQTT_ERR_SUCCESS:
      LOG.warning("MQTT %s could not be queued", label)

  def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
    if any(code.is_failure for code in reason_codes):
      LOG.error("MQTT subscription to %s rejected", self.topics.command)

  def _on_message(self, client, userdata, message):
    if message.topic != self.topics.command or message.retain or len(message.payload) > MAX_COMMAND_BYTES:
      return
    self.loop.call_soon_threadsafe(self._enqueue, monotonic(), message.payload)

  def _enqueue(self, received, payload):
    try:
      self.commands.put_nowait((received, payload))
    except asyncio.QueueFull:
      LOG.warning("Command queue full; dropping the command")
      self.metrics.dropped.add(reason="queue_full")

  def _on_disconnect(self, client, userdata, flags, reason_code, properties):
    if reason_code.is_failure:
      LOG.warning("MQTT disconnected (%s); reconnecting", reason_code)
      # paho's thread: the count is taken on the loop, with every other change.
      self.loop.call_soon_threadsafe(self.metrics.disconnections.add)

  def _on_connect_fail(self, client, userdata):
    LOG.warning("MQTT connection to %s failed; retrying", self.config.mqtt_host)

  async def start(self) -> None:
    self.loop = asyncio.get_running_loop()
    self.client.connect_async(self.config.mqtt_host, self.config.mqtt_port, keepalive=20)
    if self.client.loop_start() != mqtt.MQTT_ERR_SUCCESS:
      raise PublishError("Cannot start MQTT loop")

  async def wait_ready(self, timeout: float = 10) -> None:
    try:
      async with asyncio.timeout(timeout):
        while not self.client.is_connected():
          await asyncio.sleep(0.1)
    except TimeoutError:
      raise PublishError("MQTT broker is unavailable") from None

  async def publish(self, topic: str, payload: dict | str, *, retain: bool = False) -> None:
    kind = "discovery" if topic.endswith("/config") else topic.rsplit("/", 1)[-1]
    if not self.client.is_connected():
      self.metrics.publications.add(topic=kind, result="failed")
      raise PublishError("MQTT broker is disconnected")
    if isinstance(payload, dict):
      payload = json.dumps(payload, separators=(",", ":"), ensure_ascii=False)
    message = self.client.publish(topic, payload, qos=1, retain=retain)
    if message.rc != mqtt.MQTT_ERR_SUCCESS:
      self.metrics.publications.add(topic=kind, result="failed")
      raise PublishError("MQTT could not queue publication")
    try:
      await asyncio.to_thread(message.wait_for_publish, 5)
      if not message.is_published():
        raise PublishError("MQTT publication acknowledgement timed out")
    except RuntimeError:
      self.metrics.publications.add(topic=kind, result="failed")
      raise PublishError("MQTT publication failed") from None
    self.metrics.publications.add(topic=kind, result="ok")

  async def stop(self) -> None:
    if self.client.is_connected():
      try:
        await self.publish(self.topics.status, '{"status":"offline"}', retain=True)
      except PublishError:
        LOG.warning("MQTT offline status could not be confirmed")
    self.client.disconnect()
    await asyncio.to_thread(self.client.loop_stop)
