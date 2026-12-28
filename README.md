# 🔌 MQTT Connection State

This custom integration creates a diagnostic sensor for MQTT devices that shows the **MQTT connection state** based on a device’s MQTT *availability* or *state* topic.

> [!TIP]
> If you have any questions or feedback, find me on the Home assistant community: [studioIngrid](https://community.home-assistant.io/u/studioingrid). \
> Or reply in the [thread](https://community.home-assistant.io/t/add-connection-state-online-offline-to-every-z2m-device-or-other-mqtt-device).

## What it can do ✅

It can:

* 🔍 **Discover** MQTT devices with connection topics
* 🔄 **Auto-update** when device information or topics change
* 🧩 Keep **one integration** with a **sub-entry per device**, migrated automatically from older versions
* 📡 Watch **any MQTT topic** as a connection state, without a device
* 🔗 **Relink** a device by its MQTT topic when Home Assistant recreates it with a new id
* ⚡ Use **actions** for bulk setup in new installs
* 🔔 Easily trigger **notification automations** using events

## 🔗 Quick Go To

* [Installation](#-installation)
* [Features](#-features)
* [Actions](#%EF%B8%8F-actions)
* [Automation ideas](#-automation-ideas)

## 📦 Installation

### 🧩 Marketplace

From Home Assistant 2026.11 the Marketplace is built in (it replaces HACS).

* Open the Marketplace (*Settings* → *Marketplace*)
* Add this as a **custom repository**:

```
https://github.com/studioIngrid/mqtt_connection_state
```

Type: `integration`

* Search for `MQTT connection state` and click *Download*
* Restart Home Assistant
* Go to *Settings* → *Devices & Services* → *Add integration* → *MQTT connection state*
* Add devices with *Add device* on the integration page (a sub-entry per device), or a free topic with *Add topic*
* Newly discovered devices should appear within ~10 minutes; confirm them to add them
* For configuring multiple devices, see [Actions](#actions)

> On Home Assistant 2026.10 or older you can still install it with HACS in the same way.

### 🛠️ Manual

The Marketplace is recommended, as it provides update notifications.

* Download this repository
* Copy it to:
  `config/custom_components/mqtt_connection_state`
* Restart Home Assistant
* Add the integration and the first device as described above

### 🐝 Zigbee2MQTT

Availability is **disabled by default** in Zigbee2MQTT.
If Home Assistant finds no availability topic for a device, the topic is built from the
friendly name in `bridge/devices` (matched on the ieee address), but only for bridges that
publish availability for other devices or for devices disabled in Zigbee2MQTT. Without any
availability the sensor stays `unknown` (or `unavailable` when the device is disabled).

Enable availability via the **web UI** or `configuration.yaml`.
Official docs:
[https://www.zigbee2mqtt.io/guide/configuration/device-availability.html](https://www.zigbee2mqtt.io/guide/configuration/device-availability.html)

#### Short version

**Z2M add-on users**
Zigbee2MQTT web UI → *Settings* → *Settings tab* → *Availability* → enable
Restart the add-on.

**Z2M Docker users**: Edit `configuration.yaml` and add or update:

```yaml
availability:
  enabled: true
```

After enabling this, availability topics will be published and devices can be discovered correctly ✅.

> 💡 **Tip — keep “last seen” available even when a device is offline**
> Add or update the following in `configuration.yaml` of your zigbee instance:
>
> ```yaml
> device_options:
>   homeassistant:
>     last_seen:
>       enabled_by_default: true
>       availability: []
> ```

### 🌐 Other MQTT devices

The integration determines the connection state by evaluating **state messages** published to MQTT. The payload may be either:

* A **plain string**, or
* A **JSON object** containing one of the following keys:

  * `state`
  * `status`
  * `availability`

The following values are treated as **online** (case-insensitive):

`true`, `online`, `on`, `1`

All other values are **offline**.

#### Examples

Plain string:

```
online
```

JSON payload:

```
{
  "state": "online"
}
OR
{
  "availability": "true"
}
```

> 💬 **Feedback welcome**
> If your device publishes availability or state messages in a different format, please open an issue or share an example payload (found in the debug log, so support can be improved.

## ✨ Features

### 🔍 Automatic Discovery

* Periodically scans the device registry for MQTT devices with availability or status topics
* If multiple topics are found, the last one is used

### 🧩 One integration, a sub-entry per device

* There is a single *MQTT connection state* entry; every monitored device is a **sub-entry** of it
* Add a device with *Add device*, or confirm a discovered device
* Remove a device by deleting its sub-entry
* **Upgrading from 0.4.x or older:** every device used to be its own config entry. On the first start
  they are folded into one entry with sub-entries. Entity ids, history, dashboards and automations keep working,
  and duplicate entries for the same device are dropped. No action needed.

### 📡 Any MQTT topic (without a device)

Use *Add topic* on the integration page to get a connection state for a topic of your own, for example
a gateway, router or script that publishes its status to MQTT.

* **Name** and **MQTT topic** are required; wildcards (`#`, `+`) are not allowed
* **Online payload** / **offline payload** are optional:
  * both empty: the usual values (`online`, `on`, `true`, `1`) are online, everything else is offline
  * online payload set: only that value is online, everything else is offline
  * only offline payload set: only that value is offline, everything else is online
* The payload may be a plain string or JSON with `state`, `status` or `availability`, as for devices
* The entity is `unknown` until the first message arrives and `unavailable` when the retained message is cleared
* It fires the same `mqtt_connection_state_changed` event (with `device_id: null`)
* Change it later with *Reconfigure* on the sub-entry

### 🔗 Device recreated by Home Assistant

If the Home Assistant device is deleted and comes back with a new id, the sensor is relinked to the
MQTT device which publishes the same connection topic. As long as no such device is found the sensor is
`unavailable`; it keeps looking and recovers by itself.

### 🧩 Entity Behavior

Each device gets one entity (diagnostic, attached to the MQTT device): `binary_sensor.<device_name>_connection_state`

* Attributes:
  * `topic`: the connection topic
  * `known_by_z2m`: whether Zigbee2MQTT still lists the device (`bridge/devices` or `bridge/groups`)
  * `disabled`: the `disabled` flag of the device in Zigbee2MQTT
* The sensor is **offline** when Zigbee2MQTT no longer knows the device, even though the retained availability message still says online
* The sensor is **unavailable** when the device is disabled in Zigbee2MQTT, or when its Home Assistant device is gone
* Devices disabled in Zigbee2MQTT get a sensor too, also when the device is disabled in Home Assistant (then the sensor is not linked to the device, so it stays visible)
* Entity values can be translated to the users defined language
* Entity names are translated to the server general language
* Currently supported languages: **EN**, **DE**, **FR**, **NL**, **ZH (Hans)**, **ES**, **IT**, **RU**, **PL**, **PT** and **SV**

### ⚡ Bulk setup

Automatically completes setup for discovered devices, avoiding repetitive clicking.
Use actions to list devices and confirm them in bulk. See [Actions](#actions).

### 🔔 Events

An event is fired on **every connection state change**, enabling flexible and scalable automations.
The first state after a restart or reload is not a change and fires no event.

Example of event format:

```
event_type: mqtt_connection_state_changed
data:
  topic: zigbee2mqtt/livingroom_motion/availability
  state: offline
  device_id: c940be963f2b3080a1d48fc5f9973298
  device_name: Livingroom motion
  entity_id: binary_sensor.livingroom_motion_connection_state
```

## ⚙️ Actions

### 📋 List New Devices

When you first install the integration, you may have **many devices** to add.
This action returns a list of newly discovered devices, which you can then use for bulk setup with *Add new devices*.

Example response:

```
new_devices: |-
  [
    {
      "id": "c940be963f2b3080a1d48fc5f9973298",
      "name": "Livingroom motion"
    },
    {
      "id": "bf3414747ac5107f90f389a78420ece3",
      "name": "Livingroom climate"
    },
  ]
```

To prepare this list as input for *Add new devices*.

### ➕ Add New Devices

This action can only be performed by **admins**. And only **previously discovered devices** can be bulk added.

The required input is a JSON string (format shown below).
Only the `"id"` field is used; all other attributes are ignored.

```
  [
    {
      "id": "c940be963f2b3080a1d48fc5f9973298",
    },
    {
      "id": "bf3414747ac5107f90f389a78420ece3",
      "name": "Livingroom climate" <------ # optional, will be ignored
    },
  ]
```

#### 🧪 Prepare Output from *List new devices*

Notes on JSON formatting:

* In JSON indentation is not important
* Brackets and commas are important
* Remove the first line: `new_devices: |-`
* Remove unwanted devices from `{` to `},`
* JSON does not allow trailing commas
* You can validate your JSON using a tool like [curious concept JSON formatter](https://jsonformatter.curiousconcept.com/)
  (enable **fix JSON** to remove trailing commas)
* If using an LLM, note that the string will be evaluated using Python’s `json.loads()`

## 🔔 Automation ideas

To get notified when devices go offline or come back online, you can create automations based on **events**.
This integration fires an event on **every connection state change**, which makes event-based automations the most flexible and scalable approach.

You can use these fields directly in triggers for automations.

### 📩 Basic notifications for offline devices

Create an automation triggered by the `mqtt_connection_state_changed` event.

Event type:

```
mqtt_connection_state_changed
```

Event data:

```
state: offline
```

![example of group event_trigger](images/group_event_trigger.png "group_event_trigger")

Example automation:

```
alias: "Notify conecction state offline"
description: "Using the mqtt_conecction_state events for monitoring"
mode: parallel
max: 50
trace:
  stored_traces: 50
triggers:
  - trigger: event
    event_type: mqtt_connection_state_changed
    event_data:
      state: offline
conditions: []
actions:
  - alias: Report offline devices in HA notifications
    action: persistent_notification.create
    data:
      title: Device offline
      message: >-
        {{ trigger.event.data.device_name }} went offline</br></br>
        <small><a href="/config/devices/device/{{ trigger.event.data.device_id }}">Device</a></small></br>
        <small>{{ now()  | as_timestamp | timestamp_custom('%H:%M') }}</small>
  - alias: If important device send notification to phone
    if:
      - condition: template
        value_template: >-
          {% set important_devices = [
            'binary_sensor.livingroom_motion_connection_state',
            'binary_sensor.livingroom_climate_connection_state'
          ] %}
          {{ trigger.event.data.entity_id in important_devices }}
    then:
      - action: notify.mobile_app_iphone
        data:
          title: Device offline
          message: "{{ trigger.event.data.device_name }} went offline"
```

### 🎯 Automations for a specific device

If you only want to monitor a specific device, you can choose from multiple trigger types depending on your preference and use case.

#### Device trigger

Use the device trigger when you prefer selecting the device through the UI and keeping the automation device-centered.

![example of device_trigger](images/device_trigger.png "device_trigger")

#### Entity trigger

Use the entity trigger if you want easy to read YAML.

![example of entity_trigger](images/entity_trigger.png "entity_trigger")

#### Event trigger

Use an event trigger and include a unique identifier such as `device_id` or `entity_id` in the event data as a filter.

Example event data:

```
state: offline
device_id: c940be963f2b3080a1d48fc5f9973298
```

![example of event_trigger](images/event_trigger.png "event_trigger")

## 🤝 Contributors

Thanks to everyone who helped improve this integration:

* [@dabo53ck](https://github.com/dabo53ck) — fixes for the Home Assistant 2026.8 single-config-entry model and the 2026.9 device-registry deprecation: duplicate devices and entries ([#7](https://github.com/studioIngrid/mqtt_connection_state/issues/7), [#8](https://github.com/studioIngrid/mqtt_connection_state/pull/8)) and [#9](https://github.com/studioIngrid/mqtt_connection_state/issues/9)
* [@mhoogenbosch](https://github.com/mhoogenbosch) — run the bridge-online recheck as a background task, fixing the ~59 s startup delay ([#11](https://github.com/studioIngrid/mqtt_connection_state/pull/11))
