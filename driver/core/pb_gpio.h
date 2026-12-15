/*
 * The virtio GPIO device's messages (virtio specification, GPIO device; Linux include/uapi/linux/virtio_gpio.h), and
 * the mapping from the Raspberry Pi GPIO resource manager's message interface that QNX's samples use (<sys/rpi_gpio.h>
 * in qnx/Raspberry-Pi-Hardware-Component-Samples, common/system/gpio). Pure C: no QNX header, tested on the host.
 */
#ifndef PB_GPIO_H
#define PB_GPIO_H

#include <stdint.h>

#define PB_GPIO_VIRTIO_ID       41u
#define PB_GPIO_F_IRQ           (1ull << 0)

/* requestq: struct virtio_gpio_request { le16 type; le16 gpio; le32 value; }, response { u8 status; u8 value; } */
#define PB_GPIO_REQ_LEN         8u
#define PB_GPIO_RESP_LEN        2u
#define PB_GPIO_MSG_GET_NAMES   0x0001u
#define PB_GPIO_MSG_GET_DIRECTION 0x0002u
#define PB_GPIO_MSG_SET_DIRECTION 0x0003u
#define PB_GPIO_MSG_GET_VALUE   0x0004u
#define PB_GPIO_MSG_SET_VALUE   0x0005u
#define PB_GPIO_MSG_SET_IRQ_TYPE 0x0006u
#define PB_GPIO_STATUS_OK       0u
#define PB_GPIO_STATUS_ERR      1u
#define PB_GPIO_DIR_NONE        0u
#define PB_GPIO_DIR_OUT         1u
#define PB_GPIO_DIR_IN          2u

/* eventq: struct virtio_gpio_irq_request { le16 gpio; }, response { u8 status; } */
#define PB_GPIO_IRQ_NONE        0x00u
#define PB_GPIO_IRQ_EDGE_RISING 0x01u
#define PB_GPIO_IRQ_EDGE_FALLING 0x02u
#define PB_GPIO_IRQ_EDGE_BOTH   0x03u
#define PB_GPIO_IRQ_LEVEL_HIGH  0x04u
#define PB_GPIO_IRQ_LEVEL_LOW   0x08u
#define PB_GPIO_IRQ_INVALID     0u
#define PB_GPIO_IRQ_VALID       1u

/* The Raspberry Pi GPIO resource manager's values (<sys/rpi_gpio.h>) */
#define PB_RPI_FUNC_IN          0u
#define PB_RPI_FUNC_OUT         1u
#define PB_RPI_FUNC_NULL        0x1fu
#define PB_RPI_EVENT_EDGE_RISING 0x1u
#define PB_RPI_EVENT_EDGE_FALLING 0x2u
#define PB_RPI_EVENT_LEVEL_HIGH 0x4u
#define PB_RPI_EVENT_LEVEL_LOW  0x8u

/* A request in the device's little-endian layout. */
void pb_gpio_request(uint8_t out[PB_GPIO_REQ_LEN], uint16_t type, uint16_t gpio, uint32_t value);

/* The virtio direction for an rpi_gpio function select, or -1 for one virtio GPIO cannot express (ALT functions). */
int pb_gpio_direction(unsigned rpi_func);

/* The rpi_gpio function for a virtio direction (an unconfigured line reads as FUNC_NULL). */
unsigned pb_gpio_function(unsigned virtio_dir);

/* The virtio interrupt type for the union of the clients' rpi_gpio detect masks on one line: edges when any client
 * wants an edge (rising, falling or both), else the level, or -1 when the mask is empty or asks for both levels. */
int pb_gpio_irq_type(unsigned detect_union);

/* Whether an interrupt on a line, with irq_type set and `level` read just after it, is one a client asking for
 * `detect` wants: a rising edge leaves the line high, a falling edge leaves it low. */
int pb_gpio_client_wants(unsigned detect, unsigned irq_type, unsigned level);

#endif
