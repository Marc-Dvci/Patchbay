#include "pb_gpio.h"

void pb_gpio_request(uint8_t out[PB_GPIO_REQ_LEN], uint16_t type, uint16_t gpio, uint32_t value)
{
    out[0] = (uint8_t)type;
    out[1] = (uint8_t)(type >> 8);
    out[2] = (uint8_t)gpio;
    out[3] = (uint8_t)(gpio >> 8);
    for (unsigned i = 0; i < 4u; i++) {
        out[4u + i] = (uint8_t)(value >> (8u * i));
    }
}

int pb_gpio_direction(unsigned rpi_func)
{
    if (rpi_func == PB_RPI_FUNC_IN) {
        return (int)PB_GPIO_DIR_IN;
    }
    if (rpi_func == PB_RPI_FUNC_OUT) {
        return (int)PB_GPIO_DIR_OUT;
    }
    return -1;
}

unsigned pb_gpio_function(unsigned virtio_dir)
{
    if (virtio_dir == PB_GPIO_DIR_IN) {
        return PB_RPI_FUNC_IN;
    }
    if (virtio_dir == PB_GPIO_DIR_OUT) {
        return PB_RPI_FUNC_OUT;
    }
    return PB_RPI_FUNC_NULL;
}

int pb_gpio_irq_type(unsigned detect_union)
{
    unsigned edges = detect_union & (PB_RPI_EVENT_EDGE_RISING | PB_RPI_EVENT_EDGE_FALLING);
    if (edges == (PB_RPI_EVENT_EDGE_RISING | PB_RPI_EVENT_EDGE_FALLING)) {
        return (int)PB_GPIO_IRQ_EDGE_BOTH;
    }
    if (edges == PB_RPI_EVENT_EDGE_RISING) {
        return (int)PB_GPIO_IRQ_EDGE_RISING;
    }
    if (edges == PB_RPI_EVENT_EDGE_FALLING) {
        return (int)PB_GPIO_IRQ_EDGE_FALLING;
    }
    unsigned levels = detect_union & (PB_RPI_EVENT_LEVEL_HIGH | PB_RPI_EVENT_LEVEL_LOW);
    if (levels == PB_RPI_EVENT_LEVEL_HIGH) {
        return (int)PB_GPIO_IRQ_LEVEL_HIGH;
    }
    if (levels == PB_RPI_EVENT_LEVEL_LOW) {
        return (int)PB_GPIO_IRQ_LEVEL_LOW;
    }
    return -1;
}

int pb_gpio_client_wants(unsigned detect, unsigned irq_type, unsigned level)
{
    switch (irq_type) {
    case PB_GPIO_IRQ_EDGE_RISING:
        return (detect & PB_RPI_EVENT_EDGE_RISING) != 0u;
    case PB_GPIO_IRQ_EDGE_FALLING:
        return (detect & PB_RPI_EVENT_EDGE_FALLING) != 0u;
    case PB_GPIO_IRQ_EDGE_BOTH:
        return level ? (detect & PB_RPI_EVENT_EDGE_RISING) != 0u : (detect & PB_RPI_EVENT_EDGE_FALLING) != 0u;
    case PB_GPIO_IRQ_LEVEL_HIGH:
        return (detect & PB_RPI_EVENT_LEVEL_HIGH) != 0u;
    case PB_GPIO_IRQ_LEVEL_LOW:
        return (detect & PB_RPI_EVENT_LEVEL_LOW) != 0u;
    default:
        return 0;
    }
}
