// Application of the Cube-2v0-EU OpenThread RCP: one OpenThread instance,
// served to the host over Spinel. The SDK's OpenThread components call
// sl_ot_create_instance() and sl_ot_ncp_init() from sl_system_init(); the
// main loop then runs OpenThread's tasklets and platform drivers.

#include <assert.h>

#include <openthread/instance.h>
#include <openthread/ncp.h>
#include <openthread/tasklet.h>
#include <openthread-system.h>

// Defined by the SDK's NCP component (ncp_hdlc.cpp), with no public header.
void otAppNcpInit(otInstance *aInstance);

static otInstance *sInstance;

otInstance *otGetInstance(void)
{
  return sInstance;
}

void sl_ot_create_instance(void)
{
  sInstance = otInstanceInitSingle();
  assert(sInstance != NULL);
}

void sl_ot_ncp_init(void)
{
  otAppNcpInit(sInstance);
}

void app_init(void)
{
}

void app_process_action(void)
{
  otTaskletsProcess(sInstance);
  otSysProcessDrivers(sInstance);
}
