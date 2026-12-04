// XNCP commands for bellows (Home Assistant's ZHA, and zigpy in general).
//
// bellows talks to an NCP's XNCP handler through the EZSP customFrame command,
// in a small protocol of its own (bellows/ezsp/xncp.py). Nabu Casa's firmware
// defines it; this is an independent implementation of the subset that makes
// sense on the Cube-2v0-EU. Every frame, in both directions, is:
//
//   command id (u16, little-endian) | status (u8) | payload
//
// A response carries the request's id with bit 15 set. An id this firmware
// does not know is answered with id 0xFFFF, which bellows reads as "not
// supported". The status is an EmberStatus, as in Nabu Casa's Gecko SDK 4.x
// builds: 0 is success, and bellows treats anything else as a failure.
//
// Implemented:
//   - supported features;
//   - manufacturing-token overrides for the manufacturer and board names,
//     which this chip's tokens leave empty;
//   - build string, flow control type and chip info, which bellows stores in
//     the network backup's metadata;
//   - route table get and set, so bellows can save the coordinator's routes in
//     its backups and restore them after a reset.
// Not implemented: manual source routes and the combined unicast (bellows
// leaves manual source routing off by default), TX power per country (no data
// for this board), the "member of all groups" mode (Nabu Casa withdrew it
// after it broke IKEA remotes), and LED control (no LED).

#include PLATFORM_HEADER
#include "ember.h"
#include "xncp.h"
#include "em_device.h"

#include "build_id.h"   // BUILD_ID and BUILD_PART, written by the build

#define XNCP_RESPONSE      0x8000u
#define XNCP_UNKNOWN       0xFFFFu
#define XNCP_HEADER_LEN    3

enum {
  XNCP_GET_SUPPORTED_FEATURES = 0x0000,
  XNCP_GET_MFG_TOKEN_OVERRIDE = 0x0002,
  XNCP_GET_BUILD_STRING       = 0x0003,
  XNCP_GET_FLOW_CONTROL_TYPE  = 0x0004,
  XNCP_GET_CHIP_INFO          = 0x0005,
  XNCP_SET_ROUTE_TABLE_ENTRY  = 0x0006,
  XNCP_GET_ROUTE_TABLE_ENTRY  = 0x0007,
};

// bellows' FirmwareFeatures bits.
#define FEATURE_MFG_TOKEN_OVERRIDES  (1u << 2)
#define FEATURE_BUILD_STRING         (1u << 3)
#define FEATURE_FLOW_CONTROL_TYPE    (1u << 4)
#define FEATURE_CHIP_INFO            (1u << 5)
#define FEATURE_RESTORE_ROUTE_TABLE  (1u << 6)

#define FEATURES  (FEATURE_MFG_TOKEN_OVERRIDES | FEATURE_BUILD_STRING \
                   | FEATURE_FLOW_CONTROL_TYPE | FEATURE_CHIP_INFO     \
                   | FEATURE_RESTORE_ROUTE_TABLE)

// EzspMfgTokenId values bellows asks about.
#define MFG_STRING      0x01
#define MFG_BOARD_NAME  0x02

#define FLOW_CONTROL_HARDWARE  0x01   // RTS/CTS, see the .slcp

#define MANUFACTURER_NAME  "Futurehome"
#define BOARD_NAME         "Cube-2v0-EU"
#define BUILD_STRING       "cube-ezsp-ncp " BUILD_ID

// The stack's route table (ember-configuration.c). Each entry's status byte
// holds the route state in its low bits and the age in bits 6 and 7, exactly
// as bellows' RouteRecordStatus encodes it.
extern sli_zigbee_route_table_entry_t sli_zigbee_route_table[];

static uint8_t put_u16(uint8_t *p, uint16_t v)
{
  p[0] = (uint8_t)v;
  p[1] = (uint8_t)(v >> 8);
  return 2;
}

static uint8_t put_u32(uint8_t *p, uint32_t v)
{
  put_u16(p, (uint16_t)v);
  put_u16(p + 2, (uint16_t)(v >> 16));
  return 4;
}

static uint16_t get_u16(const uint8_t *p)
{
  return (uint16_t)(p[0] | (p[1] << 8));
}

static uint8_t put_bytes(uint8_t *p, const char *s, uint8_t max)
{
  uint8_t n = 0;
  while (s[n] != '\0' && n < max) {
    p[n] = (uint8_t)s[n];
    n++;
  }
  return n;
}

EmberStatus emberAfPluginXncpIncomingCustomFrameCallback(uint8_t messageLength,
                                                         uint8_t *messagePayload,
                                                         uint8_t *replyPayloadLength,
                                                         uint8_t *replyPayload)
{
  if (messageLength < XNCP_HEADER_LEN) {
    return EMBER_BAD_ARGUMENT;   // not an XNCP frame; bellows sees "unsupported"
  }

  uint16_t command = get_u16(messagePayload);
  const uint8_t *arg = messagePayload + XNCP_HEADER_LEN;
  uint8_t arg_len = messageLength - XNCP_HEADER_LEN;
  uint8_t *out = replyPayload + XNCP_HEADER_LEN;
  const uint8_t room = EMBER_MAX_CUSTOM_EZSP_MESSAGE_PAYLOAD - XNCP_HEADER_LEN;
  uint8_t n = 0;
  uint16_t response = command | XNCP_RESPONSE;
  EmberStatus status = EMBER_SUCCESS;

  switch (command) {
    case XNCP_GET_SUPPORTED_FEATURES:
      n += put_u32(out, FEATURES);
      break;

    case XNCP_GET_MFG_TOKEN_OVERRIDE:
      if (arg_len < 1) {
        status = EMBER_BAD_ARGUMENT;
      } else if (arg[0] == MFG_STRING) {
        n += put_bytes(out, MANUFACTURER_NAME, room);
      } else if (arg[0] == MFG_BOARD_NAME) {
        n += put_bytes(out, BOARD_NAME, room);
      }
      // Any other token: an empty override, so bellows uses the chip's value.
      break;

    case XNCP_GET_BUILD_STRING:
      n += put_bytes(out, BUILD_STRING, room);
      break;

    case XNCP_GET_FLOW_CONTROL_TYPE:
      out[n++] = FLOW_CONTROL_HARDWARE;
      break;

    case XNCP_GET_CHIP_INFO: {
      n += put_u32(out, SRAM_SIZE);
      uint8_t len = put_bytes(out + n + 1, BUILD_PART, room - n - 1);
      out[n] = len;   // zigpy CharacterString: u8 length, then the text
      n += 1 + len;
      break;
    }

    case XNCP_SET_ROUTE_TABLE_ENTRY:
      // index, destination, next hop, status, cost
      if (arg_len < 7 || arg[0] >= emberRouteTableSize()) {
        status = EMBER_BAD_ARGUMENT;
      } else {
        sli_zigbee_route_table_entry_t *e = &sli_zigbee_route_table[arg[0]];
        e->destination = get_u16(arg + 1);
        e->nextHop = get_u16(arg + 3);
        e->status = arg[5];
        e->cost = arg[6];
        e->networkIndex = 0;
      }
      break;

    case XNCP_GET_ROUTE_TABLE_ENTRY:
      if (arg_len < 1 || arg[0] >= emberRouteTableSize()) {
        // bellows parses the payload before it looks at the status, so an
        // error still carries a zeroed entry; otherwise it reports a malformed
        // frame instead of the error.
        status = EMBER_BAD_ARGUMENT;
        for (; n < 6; n++) {
          out[n] = 0;
        }
      } else {
        const sli_zigbee_route_table_entry_t *e = &sli_zigbee_route_table[arg[0]];
        n += put_u16(out + n, e->destination);
        n += put_u16(out + n, e->nextHop);
        out[n++] = e->status;
        out[n++] = e->cost;
      }
      break;

    default:
      response = XNCP_UNKNOWN;
      break;
  }

  put_u16(replyPayload, response);
  replyPayload[2] = status;
  *replyPayloadLength = XNCP_HEADER_LEN + n;
  return EMBER_SUCCESS;
}
