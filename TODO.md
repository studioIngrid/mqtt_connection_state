# TODO - mqtt_connection_state

## Sensor voor uitgeschakelde (disabled) Z2M-apparaten

Probleem: een apparaat dat in Z2M op `disabled: true` staat, is in Home Assistant
niet te herkennen. De discovery-config blijft in de broker staan, de entiteiten
houden hun laatste waarde en worden niet `unavailable`, en het device-register
heeft geen vlag. Gevolg (2026-12-19): de automation "| Zigbee wake routers" bleef
`Eetkamer zigbee router` elke 4 minuten proberen. Nu opgelost met een handmatige
uitsluitlijst in `packages/system/z2m/system_z2m_wake_routers.yaml`.

Z2M publiceert het wel: `<base_topic>/bridge/devices` (retained) bevat per
apparaat een veld `disabled` (true/false). Op 2026-12-20 waren dat: Eetkamer
zigbee router, Woonkamer blaster, Woonkamer kerstboom.

Idee:
- [ ] Per apparaat een `disabled`-attribuut of aparte binary_sensor
      (`..._disabled`) toevoegen, gevoed door `bridge/devices`. Die payload wordt
      in `binary_sensor.py` (`_on_bridge_list`) al uitgelezen voor de namen.
- [ ] Werkt voor beide netwerken: `zigbee2mqtt` en `zigbee2mqtt-hub`.
- [ ] Bij wijziging van `disabled` direct bijwerken (bridge/devices wordt opnieuw
      gepubliceerd bij elke wijziging).
- [ ] Daarna in `system_z2m_wake_routers.yaml` de handmatige `uitgesloten`-lijst
      vervangen door een filter op deze sensor.
- [ ] Controleren of de sensor ook goed werkt bij een Z2M- of HA-herstart
      (retained bericht, apparaat nog niet bekend).

Open: attribuut op de bestaande connection_state-sensor, of een aparte entiteit?
Aparte entiteit is makkelijker te filteren in templates.
