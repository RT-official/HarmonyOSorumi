from __future__ import annotations

import struct
from pathlib import Path
from typing import BinaryIO


EXT4_SUPERBLOCK_OFFSET = 1024
EXT4_SUPERBLOCK_SIZE = 1024
EXT4_MAGIC = 0xEF53
EXT4_EXTENT_MAGIC = 0xF30A


class Ext4ImageError(ValueError):
    """Esta classe indica que a imagem não possui a estrutura ext4 esperada e só faz error handling disso."""


class Ext4Image:
    """
    Esta classe vai implementa a leitura mínima necessária para as imagens de módulo oficiais.
    Este parser foi criado durante a pesquisa para extrair o ArkWebCore sem
    montar imagens no host. Ele opera somente em leitura e suporta os inodes
    baseados em extents utilizados pelos arquivos observados no emulador.
    """

    def __init__(self, path: Path,):

        self.path = path
        self.file: BinaryIO = path.open("rb")

        try:

            self.file.seek(EXT4_SUPERBLOCK_OFFSET)
            superblock = self.file.read(EXT4_SUPERBLOCK_SIZE)

            if len(superblock) != EXT4_SUPERBLOCK_SIZE or struct.unpack_from("<H", superblock, 56)[0] != EXT4_MAGIC:

                raise Ext4ImageError(f"[X] not an ext4 filesystem: {path}")

            self.block_size = 1024 << struct.unpack_from("<I", superblock, 24)[0]
            self.inodes_per_group = struct.unpack_from("<I", superblock, 40)[0]
            self.inode_size = struct.unpack_from("<H", superblock, 88)[0]
            self.descriptor_size = max(32, struct.unpack_from("<H", superblock, 254)[0])
            first_data_block = struct.unpack_from("<I", superblock, 20)[0]
            self.group_descriptor_offset = (first_data_block + 1) * self.block_size

        except Exception:

            self.file.close()

            raise

    def close(self) -> None:

        self.file.close()

    def __enter__(self) -> Ext4Image:

        return self

    def __exit__(self, *_arguments: object,) -> None:

        self.close()

    def _read_at(self, offset: int, size: int,) -> bytes:

        self.file.seek(offset)
        data = self.file.read(size)

        if len(data) != size:

            raise Ext4ImageError("[X] truncated ext4 image")

        return data

    def _inode(self, number: int,) -> bytes:

        if number <= 0:

            raise Ext4ImageError(f"[X] invalid ext4 inode: {number}")

        index = number - 1
        group, local = divmod(index, self.inodes_per_group)
        descriptor = self._read_at(

            self.group_descriptor_offset + group * self.descriptor_size,
            self.descriptor_size,

        )
        table = struct.unpack_from("<I", descriptor, 8)[0]

        if self.descriptor_size >= 64:

            table |= struct.unpack_from("<I", descriptor, 40)[0] << 32

        return self._read_at(

            table * self.block_size + local * self.inode_size,
            self.inode_size,

        )

    def _extent_blocks(self, node: bytes,) -> list[tuple[int, int, int]]:

        magic, entries, _maximum, depth = struct.unpack_from("<HHHH", node, 0)

        if magic != EXT4_EXTENT_MAGIC:

            raise Ext4ImageError("[X] ext4 inode does not use extents")

        blocks: list[tuple[int, int, int]] = []

        for index in range(entries):

            entry = 12 + index * 12
            logical = struct.unpack_from("<I", node, entry)[0]

            if depth == 0:

                length, start_high, start_low = struct.unpack_from("<HHI", node, entry + 4)
                length &= 0x7FFF
                blocks.append((logical, length, (start_high << 32) | start_low))

            else:

                leaf_low, leaf_high = struct.unpack_from("<IH", node, entry + 4)
                child = self._read_at(

                    ((leaf_high << 32) | leaf_low) * self.block_size,
                    self.block_size,

                )
                blocks.extend(self._extent_blocks(child))

        return blocks

    def read_inode(self, number: int,) -> bytes:

        inode = self._inode(number)
        size = struct.unpack_from("<I", inode, 4)[0]

        if len(inode) >= 112:

            size |= struct.unpack_from("<I", inode, 108)[0] << 32

        output = bytearray(size)

        for logical, length, physical in self._extent_blocks(inode[40:100]):

            offset = logical * self.block_size
            count = min(length * self.block_size, max(0, size - offset))

            if count:

                output[offset : offset + count] = self._read_at(physical * self.block_size, count)

        return bytes(output)

    def find(self, path: str,) -> int:

        inode_number = 2

        for component in (part for part in path.split("/") if part):

            directory = self.read_inode(inode_number)
            offset = 0
            found: int | None = None

            while offset + 8 <= len(directory):

                child, record_length, name_length = struct.unpack_from("<IHB", directory, offset)

                if record_length < 8 or offset + record_length > len(directory):

                    break

                name = directory[offset + 8 : offset + 8 + name_length].decode("utf-8", "surrogateescape")

                if child and name == component:

                    found = child

                    break

                offset += record_length

            if found is None:

                raise FileNotFoundError(path)

            inode_number = found

        return inode_number

    def extract(self, source: str, destination: Path,) -> None:

        payload = self.read_inode(self.find(source))
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(payload)
