/*
 * SPDX-License-Identifier: GPL-2.0-only
 * Copyright (C) Keowu
 *
 * Wrapper virtio-pci de compatibilidade para o teleport-express do emulador
 * Huawei do HarmonyOS NEXT.
 *
 * Esta implementação foi reconstruída a partir do Emulator.exe 5.1.0.505 e
 * do banco Emulator.exe.i64. O binário preserva referências ao arquivo
 * hw/teleport-express/teleport_express_pci.c e permitiu confirmar as
 * seguintes rotinas:
 *
 *   0x14011AF70  teleport_express_pci_register_types
 *   0x14011B010  teleport_express_pci_instance_init
 *   0x14011B060  teleport_express_pci_class_init
 *   0x14011B830  teleport_express_pci_realize
 *
 * A análise confirmou o tipo QOM "teleport", seu pai "virtio-pci", o child
 * "teleport-express", o PCI device ID 0x0380, a revisão 1 e o hotplug
 * desativado. O comportamento também foi correlacionado com a enumeração PCI
 * e com os logs de uma execução real do emulador original.
 *
 * O realize proprietário ainda prepara nomes de drivers Express e propaga
 * propriedades globais de display. Esta camada reproduz somente o contrato
 * PCI necessário; o restante pertence ao dispositivo de compatibilidade e à
 * configuração do host. Portanto, o código não deve ser tratado como uma
 * reprodução 1:1 da implementação privada da Huawei.
 *
 * João Vitor (@Keowu), agosto de 2026.
 */

#include "qemu/osdep.h"
#include "hw/pci/pci.h"
#include "hw/virtio/teleport-express.h"
#include "hw/virtio/virtio-pci.h"
#include "qapi/error.h"
#include "qemu/module.h"
#include "qom/object.h"

/* Nome QOM confirmado em teleport_express_pci_register_types. */
#define TYPE_TELEPORT_EXPRESS_PCI "teleport"

typedef struct TeleportExpressPCIState TeleportExpressPCIState;
DECLARE_INSTANCE_CHECKER(TeleportExpressPCIState, TELEPORT_EXPRESS_PCI, TYPE_TELEPORT_EXPRESS_PCI)

struct TeleportExpressPCIState {

    VirtIOPCIProxy parent_obj;
    TeleportExpressState vdev;

};

static void teleport_pci_realize(VirtIOPCIProxy *vpci_dev, Error **errp) {

    TeleportExpressPCIState *state = TELEPORT_EXPRESS_PCI(vpci_dev);

    /*
     * O guest vincula o device virtio ID 32 pela faixa PCI do virtio 1.0.
     * A rotina original realiza o child teleport-express no barramento do
     * proxy e encaminha o erro ao chamador, comportamento mantido aqui.
     */
    virtio_pci_force_virtio_1(vpci_dev);
    if (!qdev_realize(DEVICE(&state->vdev), BUS(&vpci_dev->bus), errp)) {
    
      return;
    }

}

static void teleport_pci_class_init(ObjectClass *klass, void *data) {

    DeviceClass *dc = DEVICE_CLASS(klass);
    VirtioPCIClass *virtio_class = VIRTIO_PCI_CLASS(klass);
    PCIDeviceClass *pci_class = PCI_DEVICE_CLASS(klass);

    virtio_class->realize = teleport_pci_realize;
    set_bit(DEVICE_CATEGORY_MISC, dc->categories);

    /*
     * O ID 0x0380 e a revisão 1 aparecem diretamente em
     * teleport_express_pci_class_init. O vendor Red Hat/Qumranet acompanha o
     * transporte virtio-pci usado pelo emulador da Huawei.
     */
    pci_class->vendor_id = PCI_VENDOR_ID_REDHAT_QUMRANET;
    pci_class->device_id = 0x0380;
    pci_class->revision = 1;
    pci_class->class_id = PCI_CLASS_OTHERS;
    dc->hotpluggable = false;

}

static void teleport_pci_instance_init(Object *obj) {

    TeleportExpressPCIState *state = TELEPORT_EXPRESS_PCI(obj);

    /*
     * O IDB mostra o estado teleport-express incorporado ao proxy PCI e
     * inicializado por virtio_instance_init_common.
     */
    virtio_instance_init_common(obj, &state->vdev, sizeof(state->vdev), TYPE_TELEPORT_EXPRESS);

}

static const VirtioPCIDeviceTypeInfo teleport_pci_info = {

    .generic_name = TYPE_TELEPORT_EXPRESS_PCI,
    .instance_size = sizeof(TeleportExpressPCIState),
    .instance_init = teleport_pci_instance_init,
    .class_init = teleport_pci_class_init,

};

static void teleport_pci_register_types(void) {

    /*
     * A TypeInfo reconstruída registra "teleport" como filho de "virtio-pci"
     * e associa os callbacks de instância e classe documentados acima.
     */
    virtio_pci_types_register(&teleport_pci_info);

}

type_init(teleport_pci_register_types)
