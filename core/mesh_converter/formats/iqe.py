"""Inter-Quake Export (IQE) Format Converter"""

import numpy as np

from core.mesh_loader import MeshData

NAME = "Inter-Quake Export (IQE) Format"
EXTENSION = ".iqe"


def convert(mesh: MeshData) -> bytes:
    """
    Convert mesh to IQE format.

    Parameters:
    - mesh: MeshData object containing bones, vertices, faces, etc.

    Returns:
    - bytes: IQE file content as bytes
    """
    iqe_lines = []

    # Helper functions to replace transformations library
    def translation_from_matrix(matrix):
        """Extract translation from 4x4 transformation matrix"""
        return matrix[:3, 3]

    def quaternion_from_matrix(matrix):
        """Return quaternion from rotation matrix."""
        matrix = np.asarray(matrix, dtype=np.float64)[:4, :4]
        m00 = matrix[0, 0]
        m01 = matrix[0, 1]
        m02 = matrix[0, 2]
        m10 = matrix[1, 0]
        m11 = matrix[1, 1]
        m12 = matrix[1, 2]
        m20 = matrix[2, 0]
        m21 = matrix[2, 1]
        m22 = matrix[2, 2]
        smatrix = np.array(
            [
                [m00 - m11 - m22, 0.0, 0.0, 0.0],
                [m01 + m10, m11 - m00 - m22, 0.0, 0.0],
                [m02 + m20, m12 + m21, m22 - m00 - m11, 0.0],
                [m21 - m12, m02 - m20, m10 - m01, m00 + m11 + m22],
            ]
        )
        smatrix /= 3.0
        w, vec = np.linalg.eigh(smatrix)
        q = vec[[3, 0, 1, 2], np.argmax(w)]
        if q[0] < 0.0:
            np.negative(q, q)
        return q

    # Calculate bone transforms if bones exist
    bone_translate = []
    bone_rotation = []
    if mesh.has_bones:
        bone_count = len(mesh.bones.parents)
        for i in range(bone_count):
            matrix = np.eye(4)
            parent_node = mesh.bones.parents[i]
            if parent_node >= 0:
                matrix = mesh.bones.matrix[parent_node]
            relative_matrix = np.dot(mesh.bones.matrix[i], np.linalg.inv(matrix))
            bone_translate.append(translation_from_matrix(relative_matrix.T))
            bone_rotation.append(quaternion_from_matrix(relative_matrix.T))

    iqe_lines.append("# Inter-Quake Export\n")
    iqe_lines.append("\n")

    # Write bone hierarchy if bones exist
    if mesh.has_bones:
        parent_child_dict = {}
        old2new = {}
        index_pool = [-1]

        for i, p in enumerate(mesh.bones.parents):
            if p not in parent_child_dict:
                parent_child_dict[p] = []
            parent_child_dict[p].append(i)

        def print_joint(index, parent_index):
            iqe_lines.append(f'joint "{mesh.bones.names[index]}" {parent_index}\n')
            x, y, z = bone_translate[index]
            w, i_quat, j, k = bone_rotation[index]
            iqe_lines.append(f"pq {-x} {y} {z} {i_quat} {-j} {-k} {w}\n")

        def deep_first_search(index, index_pool, parent_index):
            index_pool[0] += 1
            current_node_index = index_pool[0]
            old2new[index] = current_node_index
            print_joint(index, parent_index)
            if index in parent_child_dict:
                for child in parent_child_dict[index]:
                    deep_first_search(child, index_pool, current_node_index)

        try:
            root_index = mesh.bones.parents.index(-1)
            deep_first_search(root_index, index_pool, -1)
        except ValueError:
            # No root bone found, create default structure
            for i in range(len(mesh.bones.names)):
                old2new[i] = i
                print_joint(
                    i,
                    mesh.bones.parents[i] if mesh.bones.parents[i] != -1 else -1,
                )

        iqe_lines.append("\n")
    else:
        old2new = {}

    geometry = mesh.mesh
    for part, (vertices, faces, slot) in enumerate(geometry.parts()):
        name = geometry.material_name(slot, f"mesh{slot}Mat")
        iqe_lines.append(f'mesh mesh{part}\nmaterial "{name}"\n\n')
        # IQE face indices are local to each mesh. Include any shared vertices
        # referenced by this part and remap every associated attribute together.
        indices = list(range(vertices.start, vertices.stop))
        local = {index: i for i, index in enumerate(indices)}
        triangles = geometry.face[faces]
        for triangle in triangles:
            for index in triangle:
                if not 0 <= index < len(geometry.position):
                    raise ValueError("IQE face vertex out of bounds")
                if index not in local:
                    local[index] = len(indices)
                    indices.append(index)

        for i in indices:
            x, y, z = geometry.position[i]
            iqe_lines.append(f"vp {-x} {y} {z}\n")
        iqe_lines.append("\n")
        if len(geometry.normal) == len(geometry.position):
            for i in indices:
                x, y, z = geometry.normal[i]
                iqe_lines.append(f"vn {-x} {y} {z}\n")
            iqe_lines.append("\n")
        if mesh.has_uvs:
            for i in indices:
                u, v = geometry.uv[i]
                iqe_lines.append(f"vt {u} {1 - v}\n")
            iqe_lines.append("\n")
        if mesh.has_bones:
            for i in indices:
                iqe_lines.append("vb")
                if i < len(mesh.bones.joints) and i < len(mesh.bones.weights):
                    for joint, weight in zip(mesh.bones.joints[i][:4], mesh.bones.weights[i][:4]):
                        if joint in old2new and weight > 0:
                            iqe_lines.append(f" {old2new[joint]} {weight}")
                iqe_lines.append("\n")
            iqe_lines.append("\n")
        for a, b, c in triangles:
            iqe_lines.append(f"fm {local[c]} {local[a]} {local[b]}\n")
        iqe_lines.append("\n")

    return "".join(iqe_lines).encode("utf-8")
