import math
import re
from pathlib import Path


class WireNumberingManager:
    """
    Gestor de Numeración por Bloques de Motor.
    Asigna rangos (100, 200, 300...) rastreando las ramas desde la carga hacia arriba,
    manteniendo las barras de alimentación (L1, N, PE) sin numeración secuencial.
    """
    RESERVED_DESTINATION_KEYWORDS = {
        'source', 'power', 'supply', 'bus', 'phases', 'phase', 'l1', 'l2', 'l3',
        'neutral', 'ground', 'pe', 'earth', 'fase', 'barra', 'distribucion',
        'breaker', 'disyuntor', 'fuente', 'conector', 'terminal', 'borner'
    }

    # Palabras clave que indican componentes de destino numerables
    _DESTINATION_PRIORITY_KEYWORDS = (
        'motor', 'contactor', 'rele', 'lamp', 'lampara', 'piloto', 'buzzer',
        'coil', 'resistor', 'sensor', 'actuator', 'dosificadora', 'boya',
        'presostato', 'interruptor', 'selector', 'button', 'mushroom',
    )
    RESERVED_NAMES = {'L1', 'L2', 'L3', 'L4', 'N', 'PE', 'GND', '+24V', '-24V', '24V+', '0V'}

    # Modo de numeración por destino: numeración basada en el componente destino
    NUMERACION_DESTINO = "Numeración por Destino"

    # Orden canonico de las fases para la Numeracion por Potencial:
    # L1 -> 1, L2 -> 2, L3 -> 3, L4 -> 4, N -> 5, GND -> 6
    # PE no aparece: segun IEC 60445:2021 §7.3.3 la designacion alfanumerica
    # del conductor de proteccion es "PE" y no un numero correlativo, por lo
    # que conserva su nombre y no consume numero en la serie.
    _PHASE_RANK = ('L1', 'L2', 'L3', 'L4', 'N', 'GND')

    # Conductores cuya identificacion es una designacion fija de la norma y no un
    # numero de la serie: IEC 60445:2021 §7.3.3 (PE). Se numeran aparte.
    _DESIGNATED_POTENTIALS = {'PE': 'PE'}

    # Componentes que AISLAN el potencial: el cable del otro lado no es del
    # mismo potencial. Mismo criterio que simulation/energy_propagation.py.
    _PHASE_ISOLATING_KEYWORDS = (
        'resistor', 'coil', 'buzzer', 'lamp', 'lampara', 'piloto',
        'motor', 'sst-c', 'vdf-c', 'power_supply_dc', 'power_supply_ac',
    )

    # Hojas secundarias de maniobra/control: en ellas la Numeracion por Potencial
    # numera NODOS electricos (ver _assign_labels_by_potential_nodes). Es la
    # misma lista de contextos que core/protection_suggestions.py.
    _SECONDARY_SHEET_KEYWORDS = ("CONTROL", "LUCES", "ALARMAS", "MANIOBRA", "PLC")

    # Componentes que son CONTACTOS (conmutadores). Dentro de este grupo los NC
    # conducen (dibujados cerrados) y los NO/NCNO separan nodos.
    _CONTACT_KEYWORDS = ('switch', 'contact', 'selector', 'boton', 'mushroom',
                         'pulsador', 'button')

    _EXCLUDED_SHEET_PREFIXES = ('PLANO UNIFILAR',)

    _terminal_role_cache = {}

    def __init__(self, app):
        self.app = app
        self.net_map = {}
        self.net_labels = {}
        self.comp_map = {}
        self._comp_sheet_key = {}

    def update_numbering(self, sheet_idx=0):
        if not hasattr(self.app, 'components') or not self.app.components:
            return

        self.net_map = {}
        self.net_labels = {}
        self._comp_sheet_key = {}

        numbering_type = "Numeración por Bloques de Motor"
        try:
            numbering_type = getattr(self.app, 'config', {}).get("wire_numbering_type", numbering_type)
        except Exception:
            pass

        if numbering_type == "Numeración por Potencial":
            components, connections = self._collect_numbering_graph()
            if not components:
                components = list(getattr(self.app, 'components', []) or [])
                connections = list(getattr(self.app, 'connections', []) or [])
            self.comp_map = {id(c): c for c in components if c is not None}
            self._group_equipotentials(
                node_mode=True,
                split_protections=True,
                components=components,
                connections=connections,
                project_components=components,
            )
            self._assign_labels_global_nodes(sheet_idx)
            return

        self.comp_map = {id(c): c for c in self.app.components if c is not None}
        self._group_equipotentials()
        self._dispatch_numbering(numbering_type, sheet_idx)

    def _collect_numbering_graph(self):
        components = []
        connections = []
        try:
            project = self.app.project
            sheets = project.sheets
            active_idx = project.active_sheet_index
        except Exception:
            return (list(getattr(self.app, 'components', []) or []),
                    list(getattr(self.app, 'connections', []) or []))

        seen_components = set()
        seen_connections = set()
        for i, sheet in enumerate(sheets):
            name = str(getattr(sheet, 'name', '') or '')
            if any(name.upper().startswith(prefix) for prefix in self._EXCLUDED_SHEET_PREFIXES):
                continue
            if i == active_idx:
                sheet_components = list(getattr(self.app, 'components', []) or [])
                sheet_connections = list(getattr(self.app, 'connections', []) or [])
            else:
                sheet_components = list(getattr(sheet, 'live_components', []) or [])
                sheet_connections = list(getattr(sheet, 'live_connections', []) or [])

            priority = 0 if self._is_secondary_sheet_name(name) else 1
            for comp in sheet_components:
                if comp is None or id(comp) in seen_components:
                    continue
                seen_components.add(id(comp))
                components.append(comp)
                self._comp_sheet_key[id(comp)] = (priority, i)
            for conn in sheet_connections:
                if conn is None or id(conn) in seen_connections:
                    continue
                seen_connections.add(id(conn))
                connections.append(conn)
        return components, connections

    def _dispatch_numbering(self, numbering_type, sheet_idx):
        """Despacha a la lógica de asignación según el tipo de numeración configurado."""
        if numbering_type == "Numeración por Código de Motor (Estructura de Bloque de Campo)":
            self._assign_labels_field_code(sheet_idx)
        elif numbering_type == "Numeración Secuencial por Regleta de Bornes":
            self._assign_labels_sequential_terminal(sheet_idx)
        elif numbering_type == "Numeración por Potencial":
            if self._is_secondary_sheet():
                # Hojas de control/maniobra: se numeran NODOS electricos.
                # Cada nodo (conductores unidos por cable, bornes, empalmes,
                # contactos NC y protecciones cerradas) recibe un numero
                # propio; un contacto abierto (NO/NCNO) o una carga separan
                # nodos y cada lado conserva SU numero. Sin el "11" global
                # de _split_by_protection.
                self._group_equipotentials(node_mode=True)
                self._assign_labels_by_potential_nodes(sheet_idx)
            else:
                # Hojas de potencia: un disyuntor es el arranque de un
                # circuito nuevo (L1 = 1, salida del breaker = 11).
                self._group_equipotentials(split_breakers=True)
                self._assign_labels_by_potential(sheet_idx)
        elif numbering_type == self.NUMERACION_DESTINO:
            self._assign_labels_by_destination(sheet_idx)
        else:
            # Estilo por defecto: Numeración por Bloques de Motor (sin cambios)
            self._assign_labels(sheet_idx)

    def _is_secondary_sheet_name(self, name):
        upper = str(name or '').upper()
        return any(k in upper for k in self._SECONDARY_SHEET_KEYWORDS)

    def _is_secondary_sheet(self):
        """True si la hoja activa es de control/maniobra (numeracion por nodos)."""
        try:
            sheet = self.app.project.get_active_sheet()
            name = str(getattr(sheet, 'name', '') or '')
        except Exception:
            return False
        return self._is_secondary_sheet_name(name)

    def _comp_is_secondary(self, c_id):
        key = getattr(self, '_comp_sheet_key', {}).get(c_id)
        if key is not None:
            return key[0] == 0
        return self._is_secondary_sheet()

    _GROUND_TAGS = {'PE', 'GND', 'TIERRA'}

    def _is_ground_component(self, comp):
        """True si el componente representa tierra/proteccion (PE).

        Se reconoce por nombre (PE/GND/Tierra), por el simbolo (T.svg y
        variantes) y por el tipo detectado por Component ('tierra').
        """
        if not comp:
            return False
        label_data = getattr(comp, 'label_data', {})
        if isinstance(label_data, dict):
            raw = str(label_data.get('name', '') or '').upper()
        else:
            raw = str(getattr(label_data, 'name', '') or '').upper()
        if raw in self._GROUND_TAGS:
            return True
        svg = str(getattr(comp, 'svg_file', '') or '').lower()
        if svg in ('t.svg', 'tierra.svg', 'ground.svg'):
            return True
        if 'tierra' in svg or 'ground' in svg:
            return True
        return str(getattr(comp, 'component_type', '') or '').lower() == 'tierra'

    def _get_comp_tag(self, comp):
        """Extrae el nombre/tag del componente de forma segura.

        Los simbolos de tierra/proteccion se normalizan a 'PE' para que la
        numeracion los trate como conductor de proteccion (IEC 60445) y no
        como una fase.
        """
        if not comp: return ""
        if self._is_ground_component(comp):
            return 'PE'
        label_data = getattr(comp, 'label_data', {})
        if isinstance(label_data, dict):
            return str(label_data.get('name', '') or '').upper()
        return str(getattr(label_data, 'name', '') or '').upper()

    def _svg_path_for(self, comp):
        svg_file = str(getattr(comp, 'svg_file', '') or '')
        if not svg_file:
            return None
        category = str(getattr(comp, 'category', '') or '').lower()
        base = str(getattr(comp, 'svg_path', '') or '')
        candidates = []
        if base:
            candidates.append(Path(base) / category / svg_file)
            candidates.append(Path(base) / svg_file)
        repo_root = Path(__file__).resolve().parent.parent
        candidates.append(repo_root / 'svgs' / category / svg_file)
        candidates.append(repo_root / 'svgs' / svg_file)
        for candidate in candidates:
            if candidate.exists():
                return candidate
        return None

    def _parse_svg_terminal_roles(self, path):
        try:
            stat = path.stat()
            cache_key = (str(path), stat.st_mtime_ns, stat.st_size)
        except Exception:
            cache_key = (str(path), 0, 0)
        if cache_key in self._terminal_role_cache:
            return self._terminal_role_cache[cache_key]
        try:
            content = path.read_text(encoding='utf-8', errors='ignore')
        except Exception:
            return []
        items = []
        for match in re.finditer(r'<(path|text|rect|ellipse)\b([^>]*)>', content):
            attrs = match.group(2)
            label_match = re.search(r'aria-label="([^"]*)"', attrs)
            if not label_match:
                continue
            label = label_match.group(1).strip().upper()
            if not label:
                continue
            x = y = None
            path_match = re.search(r'\bd="([^"]*)"', attrs)
            if path_match:
                coord_match = re.search(r'[Mm]\s*([-\d.]+)[,\s]+([-\d.]+)', path_match.group(1))
                if coord_match:
                    x = float(coord_match.group(1))
                    y = float(coord_match.group(2))
            if x is None:
                x_match = re.search(r'\bx="([-\d.]+)"', attrs)
                y_match = re.search(r'\by="([-\d.]+)"', attrs)
                if x_match:
                    x = float(x_match.group(1))
                if y_match:
                    y = float(y_match.group(1))
            if x is None or y is None:
                continue
            items.append((label, x, y))
        self._terminal_role_cache[cache_key] = items
        return items

    def _get_terminal_roles(self, comp):
        points = list(getattr(comp, 'conn_points', []) or [])
        roles = [''] * len(points)
        if not points:
            return roles
        path = self._svg_path_for(comp)
        if path is None:
            return roles
        items = self._parse_svg_terminal_roles(path)
        if not items:
            return roles

        size = getattr(comp, 'size', [0, 0]) or [0, 0]
        width = max([getattr(p, 'x', 0) for p in points] + [size[0] if len(size) > 0 else 0, 1])
        height = max([getattr(p, 'y', 0) for p in points] + [size[1] if len(size) > 1 else 0, 1])
        edge = height * 0.25
        tolerance = max(8.0, width * 0.25)

        for i, point in enumerate(points):
            py = getattr(point, 'y', 0)
            side = 'top' if py < height / 2 else 'bottom'
            candidates = []
            for label, lx, ly in items:
                label_side = 'top' if ly < edge else ('bottom' if ly > height - edge else None)
                if label_side == side:
                    candidates.append((label, lx))
            if not candidates:
                continue
            label, lx = min(candidates, key=lambda item: abs(item[1] - getattr(point, 'x', 0)))
            if abs(lx - getattr(point, 'x', 0)) <= tolerance:
                roles[i] = label
        return roles

    def _group_equipotentials(self, split_breakers=False, node_mode=False,
                              split_protections=False, components=None,
                              connections=None, project_components=None):
        """Agrupa los puntos de conexion en redes electricas (union-find).

        Cuando split_breakers=True (Numeración por Potencial en hojas de
        potencia) cada polo de un componente multi-polo (breaker, contactor,
        borne de 3 posiciones...) debe conservar su propia red, porque la
        barra L1 y la L2 son POTENCIALES DISTINTOS que no deben mezclarse.

        Cuando node_mode=True (Numeración por Potencial en hojas de control)
        la unidad es el NODO electrico: los puntos unidos por un conductor
        continuo (cable, borne, empalme, contacto NC, proteccion cerrada)
        comparten nodo; los contactos abiertos (NO/NCNO) y las cargas
        separan nodos y cada lado conserva SU numero.
        """
        components = list(self.app.components if components is None else components)
        connections = list(self.app.connections if connections is None else connections)

        parent = {}
        point_phase = {}

        def find(i):
            if parent.setdefault(i, i) == i:
                return i
            parent[i] = find(parent[i])
            return parent[i]

        def union(i, j):
            root_i, root_j = find(i), find(j)
            if root_i != root_j:
                parent[root_i] = root_j

        for conn in connections:
            p1 = (id(conn.start_component), conn.start_point_idx)
            p2 = (id(conn.end_component), conn.end_point_idx)
            union(p1, p2)
            t1 = self._get_comp_tag(conn.start_component)
            t2 = self._get_comp_tag(conn.end_component)
            if t1 in self.RESERVED_NAMES:
                point_phase[p1] = t1
            if t2 in self.RESERVED_NAMES:
                point_phase[p2] = t2

        for comp in components:
            if comp is None: continue
            svg = str(getattr(comp, 'svg_file', '') or '').lower()
            tag = self._get_comp_tag(comp)
            is_terminal = 'borner' in svg or tag.startswith('X')
            is_bus_connector = any(x in svg for x in ['fase', 'conxn2'])
            is_junction = is_bus_connector or any(x in svg for x in ['punto', 'empalme', 'junction', 'conxn', 'distribuidor'])
            is_bridge = any(x in svg for x in ['puente', 'bridge', 'jumper'])
            is_breaker = ('breaker' in svg) or (tag == 'Q1')
            is_protection = self._starts_circuit(comp) if split_protections else is_breaker
            pts = getattr(comp, 'conn_points', [])
            if not pts: continue

            if node_mode and getattr(comp, 'component_type', '') == 'junction':
                # Puntos de empalme reales (JunctionComponent): su svg_file
                # viene vacio, se detectan por el tipo. Unen sus puntos.
                is_junction = True

            if is_protection:
                closed_in_control = (
                    not split_breakers
                    and (not split_protections or self._comp_is_secondary(id(comp)))
                    and is_breaker
                )
                if closed_in_control:
                    half = len(pts) // 2
                    for i in range(half):
                        union((id(comp), i), (id(comp), i + half))
            elif is_junction or is_bridge:
                for i in range(len(pts) - 1):
                    pi = (id(comp), i)
                    pj = (id(comp), i + 1)
                    fi = point_phase.get(pi)
                    fj = point_phase.get(pj)
                    if fi and fj and fi != fj:
                        continue
                    union(pi, pj)
            elif is_terminal:
                if split_breakers or node_mode:
                    # Bornes multi-polo (borner-3.svg): puntos [pos0,pos1,...,sal0,sal1,...].
                    # Unir SOLO dentro de cada posicion/polo.
                    n = len(pts)
                    half = n // 2
                    if n == 2 * half and half >= 1:
                        for i in range(half):
                            union((id(comp), i), (id(comp), i + half))
                    elif n == 2:
                        union((id(comp), 0), (id(comp), 1))
                else:
                    # Comportamiento original: unir pares consecutivos.
                    for i in range(0, len(pts) - 1, 2):
                        union((id(comp), i), (id(comp), i + 1))
            elif node_mode and self._is_closed_contact(comp, svg):
                # Contacto NC (dibujado cerrado): conduce, misma red en su
                # entrada y su salida. Los NO/NCNO no llegan aqui: separan.
                half = len(pts) // 2
                for i in range(half):
                    union((id(comp), i), (id(comp), i + half))

        # conxn.svg y conxn2.svg representan los extremos de un MISMO enlace.
        # El nombre del enlace (A, B, 1, 2...) identifica el conductor en TODO
        # el proyecto: dos conxn/conxn2 con el mismo nombre son el mismo nodo
        # aunque esten en hojas distintas, como si el cable nunca se cortara.
        # Se aplica en TODOS los estilos de numeracion.
        local_ids = set(self.comp_map)
        if project_components is None:
            try:
                project_comps = self.app.get_all_project_components()
            except Exception:
                project_comps = getattr(self.app, 'components', [])
        else:
            project_comps = project_components
        name_comps = {}
        for comp in project_comps:
            if comp is None: continue
            svg = str(getattr(comp, 'svg_file', '') or '').lower()
            if svg in ('conxn.svg', 'conxn2.svg'):
                tag = self._get_comp_tag(comp)
                name_comps.setdefault(tag, []).append(comp)
        for tag, comps_list in name_comps.items():
            # Solo enlaces presentes en la hoja activa: asi no se introducen
            # redes remotas que puedan desplazar la numeracion local.
            if not any(id(comp) in local_ids for comp in comps_list):
                continue
            if len(comps_list) < 2: continue
            for i in range(len(comps_list) - 1):
                for p1 in range(len(getattr(comps_list[i], 'conn_points', []) or [])):
                    for p2 in range(len(getattr(comps_list[i+1], 'conn_points', []) or [])):
                        union((id(comps_list[i]), p1), (id(comps_list[i+1]), p2))

        self.net_map = {p: find(p) for p in parent}

    def _is_closed_contact(self, comp, svg):
        """True si el componente es un contacto NC (dibujado cerrado).

        Los simbolos mixtos NCNO (paro de emergencia, boton NC/NO) se
        tratan como ABIERTOS: es su estado sin energizar.
        """
        if not any(k in svg for k in self._CONTACT_KEYWORDS):
            return False
        return 'nc' in svg and 'ncno' not in svg

    def _assign_labels(self, sheet_idx):
        # 1. Asignación de Nombres Reservados a la Barra (Prioridad Máxima)
        reserved_names = self.RESERVED_NAMES
        potential_reserved = {}

        for (c_id, p_idx), net_root in self.net_map.items():
            comp = self.comp_map.get(c_id)
            tag = self._get_comp_tag(comp)

            if tag in reserved_names:
                if tag not in potential_reserved:
                    potential_reserved[tag] = []
                pos_y = self._get_net_sort_key(net_root)[1]
                potential_reserved[tag].append((net_root, pos_y))

        processed_nets = set()

        # MODIFICACIÓN 2: Etiquetar todas las redes conectadas a la barra con su nombre (ej. L1)
        for name, candidates in potential_reserved.items():
            for net_root, _ in candidates:
                self.net_labels[net_root] = name
                processed_nets.add(net_root)

        # 2. Crear grafos de relación para rastreo bidireccional
        net_to_comps = {}
        comp_to_nets = {}
        for (c_id, p_idx), net_root in self.net_map.items():
            net_to_comps.setdefault(net_root, set()).add(c_id)
            comp_to_nets.setdefault(c_id, set()).add(net_root)

        # 3. Identificar motores en el plano y ordenarlos de izquierda a derecha (Eje X)
        motors = []
        for c_id, comp in self.comp_map.items():
            tag = self._get_comp_tag(comp)
            if tag.startswith('M'):
                motors.append(comp)

        motors.sort(key=lambda c: getattr(c, 'x', 0))

        # 4. Rastrear ramas de motores (BFS) y numerar por bloques (100, 200...)
        for index, motor in enumerate(motors, 1):
            base_block = index * 100
            branch_nets = set()

            queue = [id(motor)]
            visited_comps = {id(motor)}

            # Recorrer todo el circuito asociado a este motor hacia arriba
            while queue:
                curr_cid = queue.pop(0)
                connected_nets = comp_to_nets.get(curr_cid, set())

                for net in connected_nets:
                    # Ignorar cables de barra principal (ya marcados en processed_nets como L1, N, etc.)
                    if net not in processed_nets and net not in branch_nets:
                        branch_nets.add(net)
                        for next_cid in net_to_comps.get(net, set()):
                            if next_cid not in visited_comps:
                                visited_comps.add(next_cid)
                                queue.append(next_cid)

            # Ordenar las redes de esta rama de Arriba-Abajo (Y) y de Izquierda-Derecha (X)
            sorted_branch_nets = list(branch_nets)
            sorted_branch_nets.sort(key=lambda net: (
                self._get_net_sort_key(net)[1],  # Y primario (De arriba hacia abajo)
                self._get_net_sort_key(net)[0]   # X secundario
            ))

            # Asignar números 101, 102... / 201, 202... a las derivaciones
            for i, net in enumerate(sorted_branch_nets, 1):
                self.net_labels[net] = str(base_block + i)
                processed_nets.add(net)

        # 5. Numeración de cables huérfanos o de control
        all_roots = set(self.net_map.values())
        unnamed_roots = list(all_roots - processed_nets)

        if unnamed_roots:
            unnamed_roots.sort(key=lambda net: (
                self._get_net_sort_key(net)[1],
                self._get_net_sort_key(net)[0]
            ))
            control_block = 900
            for i, net in enumerate(unnamed_roots, 1):
                self.net_labels[net] = str(control_block + i)

    def _get_net_sort_key(self, net_root):
        nodes = [p for p, root in self.net_map.items() if root == net_root]
        min_x, min_y = 999999, 999999
        found = False

        for c_id, p_idx in nodes:
            comp = self.comp_map.get(c_id)
            if not comp: continue

            pts = getattr(comp, 'conn_points', [])
            if p_idx < len(pts):
                gx = comp.x + pts[p_idx].x
                gy = comp.y + pts[p_idx].y
                min_x = min(min_x, gx)
                min_y = min(min_y, gy)
                found = True

        return (min_x, min_y) if found else (999999, 999999)

    def get_label_for_connection(self, connection):
        if not connection: return ""
        try:
            p1 = (id(connection.start_component), connection.start_point_idx)
            root = self.net_map.get(p1)
            label = self.net_labels.get(root, "")

            # Corrección: cuando varias fases (L1/L2/L3/N) comparten el mismo
            # net_root (p. ej. convergen en un nodo de unión común), el mapeo
            # net_labels[root] queda con un único nombre tras la sobrescritura.
            # Para no mal-etiquetar, si el cable parte de un componente de fase,
            if label in self.RESERVED_NAMES:
                start_tag = self._get_comp_tag(connection.start_component)
                if start_tag in self.RESERVED_NAMES:
                    return start_tag
            return label
        except Exception:
            return ""

    # HELPERS COMUNES (no modifican el estilo por Bloques de Motor)

    def _collect_reserved_nets(self):
        """Marca las redes conectadas a nombres reservados (L1, N, PE, +24V...).

        Retorna (processed_nets, potential_reserved) donde
        processed_nets es un set con los roots reservados y
        potential_reserved es un dict {name: [net_root,...]}.
        """
        reserved_names = self.RESERVED_NAMES
        potential_reserved = {}

        for (c_id, p_idx), net_root in self.net_map.items():
            comp = self.comp_map.get(c_id)
            tag = self._get_comp_tag(comp)
            if tag in reserved_names:
                potential_reserved.setdefault(tag, []).append(net_root)

        processed_nets = set()
        for name, roots in potential_reserved.items():
            for net_root in roots:
                self.net_labels[net_root] = name
                processed_nets.add(net_root)
        return processed_nets, potential_reserved

    def _build_graphs(self):
        """Construye las relaciones red->componentes, componente->redes y
        componente->(red->indice de punto). El indice de punto es necesario
        para que _resolve_net_potentials NO propague el potencial entre
        polos aislados de un componente multi-polo (contactor, rele termico,
        borne, motor), donde cada polo es un circuito independiente."""
        net_to_comps = {}
        comp_to_nets = {}
        comp_to_net_points = {}
        for (c_id, p_idx), net_root in self.net_map.items():
            net_to_comps.setdefault(net_root, set()).add(c_id)
            comp_to_nets.setdefault(c_id, set()).add(net_root)
            comp_to_net_points.setdefault(c_id, {}).setdefault(net_root, []).append(p_idx)
        return net_to_comps, comp_to_nets, comp_to_net_points

    def _get_potential(self, comp):
        """Potencial declarado por una FUENTE (fuente DC/AC o Variador).

        OJO: en el resto de componentes el campo 'voltaje' de la etiqueta es la
        tension de chapa (220, 24V AC...), NO un potencial de nodo, asi que no
        debe usarse para agrupar cables; solo se lee en las fuentes, donde si
        representa la tension de salida.
        """
        if comp is None:
            return ""
        svg = str(getattr(comp, 'svg_file', '') or '').lower()
        if not any(k in svg for k in ('power_supply_dc', 'power_supply_ac', 'vdf-c')):
            return ""
        label_data = getattr(comp, 'label_data', {}) or {}
        if isinstance(label_data, dict):
            raw = label_data.get('voltaje') or label_data.get('voltage') or ''
        else:
            raw = getattr(label_data, 'voltaje', '') or ''
        return str(raw).strip().upper().replace(' ', '')

    def _get_source_potentials(self, comp):
        declared = self._get_potential(comp)
        if not declared:
            return {}
        points = list(getattr(comp, 'conn_points', []) or [])
        roles = self._get_terminal_roles(comp)
        outputs = {}
        for index, role in enumerate(roles):
            if role == '+':
                outputs[index] = f'+{declared}'
            elif role == '-':
                outputs[index] = '0'
        if outputs:
            return outputs
        return {index: declared for index in range(len(points))}

    # Protecciones: al atravesarlas arranca un circuito nuevo y por ahi cambia la
    # numeracion (L1 = 1, y la salida del breaker de control = 11).
    _PROTECTION_KEYWORDS = (
        'breaker', 'disyuntor', 'fuse', 'fusible',
        'rele-thermal', 'thermal-overload', 'rele_termico', 'termo',
    )

    def _is_supply(self, comp):
        """True si el componente es la barra de alimentacion (fase.svg: L1, L2,
        L3, N, PE...). Son el ORIGEN real del circuito y las unicas que siembran
        el numero base del potencial. Los conectores de borna (conxn/conxn2) NO
        son barras: son la entrada de alimentacion de la hoja, y aunque no
        sembren un potencial propio, ese cable pertenece al mismo circuito que
        la barra de origen.
        """
        if comp is None:
            return False
        if getattr(comp, 'component_type', '') == 'fase':
            return True
        return 'fase' in str(getattr(comp, 'svg_file', '') or '').lower()

    def _conducts_phase(self, comp):
        """True si el potencial de fase atraviesa internamente el componente.

        Las cargas (bobinas, resistencias, pilotos...) aislan: el cable del otro
        lado del componente no pertenece a la misma fase. Bornas, puntos de
        union, contactores, selectores, etc. si conducen.
        """
        if comp is None:
            return False
        svg = str(getattr(comp, 'svg_file', '') or '').lower()
        return not any(k in svg for k in self._PHASE_ISOLATING_KEYWORDS)

    def _comp_order_key(self, c_id):
        """Clave de orden estable de un componente. No usar id(): cambia entre
        ejecuciones y hacia que la numeracion dependa del orden de los elementos."""
        comp = self.comp_map.get(c_id)
        if comp is None:
            return (0.0, 0.0, '', 0)
        pts = getattr(comp, 'conn_points', []) or []
        px, py = (getattr(pts[0], 'x', 0), getattr(pts[0], 'y', 0)) if pts else (0, 0)
        return (getattr(comp, 'y', 0) + py, getattr(comp, 'x', 0) + px,
                self._get_comp_tag(comp), len(pts))

    def _net_order_key(self, net_root):
        """Clave de orden estable de una red, de arriba abajo y de izquierda a
        derecha, para que la numeracion salga siempre en el mismo orden."""
        kx, ky = self._get_net_sort_key(net_root)
        return (ky, kx)

    def _resolve_net_potentials(self):
        """Determina el potencial electrico (L1, L2, L3, N, PE...) de cada red.

        Se siembran las redes de las barras de fase y de las fuentes DC/AC/VFD, y
        luego el potencial se propaga de red a red a traves de los componentes
        conductores, de modo que un cable alimentado desde L1 hereda L1 aunque
        pase por bornas, contactores o selectores.

        La propagacion va por ondas: gana el potencial mas proximo a su barra y, a
        igualdad de distancia, el de menor rango de fase (L1 antes que L2, L2 antes
        que L3...). Asi el resultado no depende del orden en que se crea el grafo.

        Devuelve (net_potential, supply_roots, feed_roots):
          supply_roots: redes de las barras fase.svg (origen del circuito)
          feed_roots:   redes de los conectores de alimentacion de la hoja
        """
        net_to_comps, comp_to_nets, comp_to_net_points = self._build_graphs()

        net_potential = {}
        supply_roots = set()
        feed_roots = set()

        def rank(pot):
            return self._potential_rank(pot)

        # 1) Semillas: barras de fase (L1, L2, L3, N, PE...) y fuentes DC/AC/VFD
        seeds = {}
        for c_id in sorted(self.comp_map, key=self._comp_order_key):
            comp = self.comp_map[c_id]
            tag = self._get_comp_tag(comp)
            is_supply = self._is_supply(comp)
            source_potentials = self._get_source_potentials(comp)
            if source_potentials:
                for p_idx, pot in source_potentials.items():
                    root = self.net_map.get((c_id, p_idx))
                    if root is None:
                        continue
                    prev = seeds.get(root)
                    if prev is None or rank(pot) < rank(prev):
                        seeds[root] = pot
                    (supply_roots if is_supply else feed_roots).add(root)
                continue
            if tag in self.RESERVED_NAMES:
                pot = tag
            else:
                continue
            for p_idx in range(len(getattr(comp, 'conn_points', []) or [])):
                root = self.net_map.get((c_id, p_idx))
                if root is None:
                    continue
                prev = seeds.get(root)
                if prev is None or rank(pot) < rank(prev):
                    seeds[root] = pot
                (supply_roots if is_supply else feed_roots).add(root)

        # 2) Propagacion del potencial a traves de los componentes conductores.
        #   La propagacion es POR POLO: en componentes multi-polo (contactor,
        #   rele termico, borne, motor) cada polo es un circuito independiente,
        #   asi que el potencial NO salta de un polo a otro.
        net_potential.update(seeds)
        seen = set(seeds)
        frontier = sorted(seeds, key=self._net_order_key)
        while frontier:
            proposals = {}
            for root in frontier:
                pot = net_potential[root]
                comps = sorted(net_to_comps.get(root, ()), key=self._comp_order_key)
                for c_id in comps:
                    if not self._conducts_phase(self.comp_map.get(c_id)):
                        continue
                    nxt_pts = comp_to_net_points.get(c_id, {}).get(root, ())
                    half = len(getattr(self.comp_map.get(c_id), 'conn_points', []) or []) // 2
                    for nxt in comp_to_nets.get(c_id, ()):
                        if nxt in seen:
                            continue
                        # Solo propagar al MISMO POLO del componente:
                        # puntos i e i+n//2 son del mismo polo.
                        if half > 0:
                            rpts = set(nxt_pts)
                            ok = any((q % half) == (p % half)
                                     for p in rpts
                                     for q in comp_to_net_points.get(c_id, {}).get(nxt, ()))
                            if not ok:
                                continue
                        prev = proposals.get(nxt)
                        if prev is None or rank(pot) < rank(prev):
                            proposals[nxt] = pot
            if not proposals:
                break
            net_potential.update(proposals)
            seen.update(proposals)
            frontier = sorted(proposals, key=self._net_order_key)

        return net_potential, supply_roots, feed_roots

    def _starts_circuit(self, comp):
        """True si el componente es una proteccion (disyuntor, fusible, rele
        termico). Al atravesarlo arranca un circuito nuevo, y por tanto la
        numeracion cambia: la alimentacion mantiene el numero de la barra y la
        salida de la proteccion ya es una derivacion.

        Un contactor, un pulsador o una borna NO cortan el circuito: el numero se
        mantiene a lo largo de todo el recorrido.
        """
        if comp is None:
            return False
        svg = str(getattr(comp, 'svg_file', '') or '').lower()
        return any(k in svg for k in self._PROTECTION_KEYWORDS)

    def _protection_outputs(self, comp):
        """Indices de los puntos de SALIDA de una proteccion.

        En los simbolos de disyuntor los puntos van ordenados como
        [entradas..., salidas...] (un polo por columna), y en los rele termico y
        contactor como [linea..., carga...], de modo que la segunda mitad de los
        puntos son siempre las salidas. Permite propagar el circuito en un solo
        sentido: la alimentacion no puede quedar "detras" de su propio breaker.
        """
        n = len(getattr(comp, 'conn_points', []) or [])
        if n < 2:
            return ()
        return range(n // 2, n)

    def _split_by_protection(self, roots, entries, net_to_comps, comp_to_nets,
                             position_key):
        """Separa las redes de un potencial en dos conjuntos.

        continuation: redes que ANTES de la primera proteccion. Llevan el
                      numero base (1, 2, 3...) porque todavia estan
                      alimentadas directamente por la barra.
        circuits:     redes YA TRAS la primera proteccion. Todas llevan
                      el MISMO numero de derivacion (base+10, es decir
                      11, 21, 31...). DENTRO de la hoja ese numero NO
                      cambia al atravesar protecciones intermedias,
                      bornas o ramales; solo cambia cuando el circuito
                      SALE de la hoja.
        """
        group = set(roots)
        continuation = set()
        circuits = []

        pending = sorted((r for r in entries if r in group), key=position_key)
        origins = set(pending)
        crossed = {r: False for r in pending}
        seq = {r: i for i, r in enumerate(pending)}
        counter = len(pending)
        queue = list(pending)

        def reach(nxt, value):
            """Marca la red como alcanzable; una proteccion traversada la marca
            aunque llegue otro camino sin cruzar. True si hay que visitarla."""
            if nxt not in group or nxt in origins:
                return False   # la barra y los conectores son el origen: no hay
                                # proteccion "detras" de ellos
            if nxt not in crossed:
                crossed[nxt] = value
                return True
            if value and not crossed[nxt]:
                crossed[nxt] = True      # ahora pasa a ser circuito nuevo
                return True
            return False

        while queue:
            root = queue.pop(0)
            comps = sorted(net_to_comps.get(root, ()), key=self._comp_order_key)
            for c_id in comps:
                comp = self.comp_map.get(c_id)
                is_prot = self._starts_circuit(comp)
                if not is_prot and not self._conducts_phase(comp):
                    continue
                if is_prot:
                    # Solo hacia las SALIDAS de la proteccion: cruzarla arranca un
                    # circuito nuevo, pero la entrada sigue siendo alimentacion.
                    targets = [self.net_map.get((c_id, i))
                               for i in self._protection_outputs(comp)]
                else:
                    targets = comp_to_nets.get(c_id, ())
                for nxt in sorted(targets, key=self._net_order_key):
                    if reach(nxt, crossed[root] or is_prot):
                        seq[nxt] = counter
                        counter += 1
                        queue.append(nxt)

        # Redes del grupo que no enlazan con la entrada
        for root in sorted(group - set(crossed), key=position_key):
            crossed[root] = True
            seq[root] = counter
            counter += 1

        # El recorrido BFS da el orden de ramificacion: ese es el orden de las
        # derivaciones, para que 11, 12, 13... salgan en el orden real del circuito.
        for root in sorted(crossed, key=lambda r: seq[r]):
            if crossed[root]:
                circuits.append(root)
            else:
                continuation.add(root)

        return continuation, circuits

    def _potential_rank(self, pot):
        """Orden de los grupos: L1, L2, L3, L4, N, GND, otros, sin potencial.

        PE no se ordena aqui: se resuelve aparte con su designacion de norma
        (IEC 60445:2021 §7.3.3) y no entra en la serie numerica.
        """
        if pot in self._PHASE_RANK:
            return self._PHASE_RANK.index(pot)
        return len(self._PHASE_RANK) + (2 if not pot else 1)

    # ESTILO: Numeración Secuencial por Regleta de Bornes
    def _assign_labels_sequential_terminal(self, sheet_idx):
        """Numeración correlativa simple (1, 2, 3...) de arriba-abajo e izq-der,
        conservando los nombres reservados de las barras (L1, N, PE, +24V...)."""
        processed_nets, _ = self._collect_reserved_nets()

        all_roots = set(self.net_map.values())
        unnamed_roots = list(all_roots - processed_nets)
        unnamed_roots.sort(key=lambda net: (
            self._get_net_sort_key(net)[1],  # Y primario (arriba -> abajo)
            self._get_net_sort_key(net)[0]   # X secundario
        ))

        page_prefix = sheet_idx * 100
        for i, net_root in enumerate(unnamed_roots, 1):
            self.net_labels[net_root] = str(page_prefix + i)

    # ESTILO: Numeración por Código de Motor (Estructura de Bloque de Campo)
    def _assign_labels_field_code(self, sheet_idx):
        """Cada campo (motor/carga) forma un bloque de campo numerado con el
        código del campo como prefijo: '<Campo>-<n>'. Las barras reservadas
        conservan su nombre."""
        processed_nets, _ = self._collect_reserved_nets()
        net_to_comps, comp_to_nets, _ = self._build_graphs()

        # Identificar campos (motores M1, M2...) ordenados de izquierda a derecha
        fields = []
        for c_id, comp in self.comp_map.items():
            tag = self._get_comp_tag(comp)
            if tag.startswith('M'):
                fields.append((tag, comp))
        fields.sort(key=lambda item: getattr(item[1], 'x', 0))

        if not fields:
            # Sin campos detectados: numerar correlativo como respaldo
            self._assign_labels_sequential_terminal(sheet_idx)
            return

        assigned_nets = set(processed_nets)
        counter = 0

        for index, (field_tag, field_comp) in enumerate(fields, 1):
            field_code = str(index)
            branch_nets = set()
            queue = [id(field_comp)]
            visited_comps = {id(field_comp)}

            while queue:
                curr_cid = queue.pop(0)
                for net in comp_to_nets.get(curr_cid, set()):
                    if net not in assigned_nets and net not in branch_nets:
                        branch_nets.add(net)
                        for next_cid in net_to_comps.get(net, set()):
                            if next_cid not in visited_comps:
                                visited_comps.add(next_cid)
                                queue.append(next_cid)

            sorted_branch = sorted(branch_nets, key=lambda net: (
                self._get_net_sort_key(net)[1],
                self._get_net_sort_key(net)[0]
            ))
            for i, net in enumerate(sorted_branch, 1):
                self.net_labels[net] = f"{field_code}-{i}"
                assigned_nets.add(net)
                counter += 1

        # Cables que no pertenecen a ningún campo (control / huérfanos)
        all_roots = set(self.net_map.values())
        unnamed_roots = list(all_roots - assigned_nets)
        unnamed_roots.sort(key=lambda net: (
            self._get_net_sort_key(net)[1],
            self._get_net_sort_key(net)[0]
        ))
        block_code = str(len(fields) + 1)
        for i, net in enumerate(unnamed_roots, 1):
            self.net_labels[net] = f"{block_code}-{i}"

    # ESTILO: Numeración por Potencial
    def _assign_labels_by_potential(self, sheet_idx):
        """Agrupa los cables por su potencial electrico y numera cada potencial.

        La barra de alimentacion (fase.svg) fija el numero base de su fase:

            L1 -> 1,  L2 -> 2,  L3 -> 3,  L4 -> 4,  N -> 5...

        Ese numero se mantiene a lo largo de TODO el recorrido ANTES de
        la primera proteccion (disyuntor). Despues de esa proteccion el
        circuito entero (troncal Y ramales) recibe UN unico numero de
        derivacion (base+10 = 11, 21, 31...):

            L1 -> 1                              alimentacion, hasta el breaker
                  11                             TODO el circuito protegido
            L2 -> 2   con  21                    y lo mismo en cada fase

        El numero NO cambia al atravesar bornas, contactores, pulsadores
        o protecciones intermedias dentro de la hoja. Solo cambia cuando
        el cable SALE de esa hoja.

        EXCEPCION: el conductor de proteccion NO se numera. Segun
        IEC 60445:2021 §7.3.3 su designacion alfanumerica es "PE", y el
        formato L+dígito de §7.3.11 es exclusivo de conductores de linea.
        El recorrido completo de tierra lleva "PE" y no consume numero en
        la serie, de modo que los potenciales siguientes no se corren.
        """
        net_potential, supply_roots, feed_roots = self._resolve_net_potentials()
        net_to_comps, comp_to_nets, _ = self._build_graphs()
        position_key = self._net_order_key

        # 1) Agrupar las redes por potencial
        groups = {}
        for root in sorted(set(self.net_map.values()), key=position_key):
            groups.setdefault(net_potential.get(root, ''), []).append(root)

        # 1b) Potenciales con designacion fija por norma (PE): se etiquetan con
        # su designacion en TODO el recorrido y quedan fuera de la serie.
        for pot, designation in self._DESIGNATED_POTENTIALS.items():
            for root in groups.pop(pot, ()):
                self.net_labels[root] = designation

        # 2) Un numero base por potencial, en orden canonico de fase
        ordered_pots = sorted(groups, key=lambda p: (self._potential_rank(p), p))

        number = 1
        for pot in ordered_pots:
            roots = groups[pot]
            supplies = [r for r in roots if r in supply_roots]
            # Todos los puntos de entrada son el CIRCUITO de la barra, no una
            # derivacion suya: la propia barra de la hoja y sus conectores de
            # alimentacion (p. ej. la entrada de L1 en la hoja de Control).
            entries = sorted(
                set(supplies) | {r for r in roots if r in feed_roots},
                key=position_key,
            )

            if entries:
                continuation, circuits = self._split_by_protection(
                    roots, entries, net_to_comps, comp_to_nets, position_key
                )
            else:
                # Sin barra ni conector no hay de donde seguir: la primera red
                # hace de circuito y las demas cuelgan de ella.
                ordered = sorted(roots, key=position_key)
                continuation = set(ordered[:1])
                circuits = ordered[1:]

            # 3) Numero base: la barra y todo lo que continua su circuito
            for root in sorted(continuation, key=position_key):
                self.net_labels[root] = str(number)

            # 4) Derivaciones: la proteccion arranca UN circuito nuevo.
            # Cada red conserva el numero de su propia fase:
            #   L1 -> 11, L2 -> 21, L3 -> 31, N -> 41...
            # DENTRO de la hoja ese numero NO cambia al atravesar
            # protecciones intermedias, bornas o ramales; solo cambia
            # cuando el circuito SALE de la hoja.
            for root in sorted(circuits, key=position_key):
                self.net_labels[root] = f"{number}1"

            number += 1

    # ESTILO: Numeración por Potencial en hojas de control/maniobra
    def _assign_labels_by_potential_nodes(self, sheet_idx):
        """Numera NODOS electricos, un numero por nodo y bloque por potencial.

        El nodo es la unidad electrica: todos los puntos unidos por un
        conductor continuo (cable, borne, empalme, contacto NC, proteccion
        cerrada) comparten el MISMO numero, incluidas sus derivaciones.
        Un contacto abierto (NO/NCNO) o una carga (bobina, lampara...)
        separan nodos: cada lado conserva el numero de SU nodo; no se
        asume que ambos lados tengan el mismo potencial.

        El numero tiene 3 digitos: el primero es la FAMILIA de potencial
        (bloque) y los dos ultimos el indice del nodo dentro de esa
        familia, ordenados de arriba abajo y de izquierda a derecha:

            L1 -> 101, 102, 103...     N -> 501, 502...
            L2 -> 201, 202...          sin potencial -> al final

        La familia de potencial si se hereda a traves de un contacto
        abierto (el circuito tras un paro de emergencia sigue siendo de
        la familia L1), pero el NODO no: de ahi que cada lado del
        contacto tenga su propio numero. La serie no vuelve a cambiar
        hasta que el conductor salga de la hoja.

        PE no se numera: IEC 60445:2021 §7.3.3 fija su designacion "PE".
        """
        net_potential, supply_roots, feed_roots = self._resolve_net_potentials()

        # 1) Agrupar los nodos por familia de potencial, en orden geometrico
        groups = {}
        for root in sorted(set(self.net_map.values()), key=self._net_order_key):
            groups.setdefault(net_potential.get(root, ''), []).append(root)

        # 1b) Potenciales con designacion fija por norma (PE)
        for pot, designation in self._DESIGNATED_POTENTIALS.items():
            for root in groups.pop(pot, ()):
                self.net_labels[root] = designation

        # 2) Un bloque de 3 digitos por familia, en orden canonico de fase
        ordered_pots = sorted(groups, key=lambda p: (self._potential_rank(p), p))

        family = 1
        for pot in ordered_pots:
            for i, root in enumerate(groups[pot], 1):
                self.net_labels[root] = f"{family}{i:02d}"
            family += 1

    def _build_global_net_order(self):
        order = {}
        for (c_id, p_idx), root in self.net_map.items():
            comp = self.comp_map.get(c_id)
            if comp is None:
                continue
            points = getattr(comp, 'conn_points', []) or []
            gx = float(getattr(comp, 'x', 0) or 0)
            gy = float(getattr(comp, 'y', 0) or 0)
            if p_idx < len(points):
                gx += float(getattr(points[p_idx], 'x', 0) or 0)
                gy += float(getattr(points[p_idx], 'y', 0) or 0)
            sheet_key = getattr(self, '_comp_sheet_key', {}).get(c_id, (1, 9999))
            key = (sheet_key[0], sheet_key[1], gy, gx)
            if root not in order or key < order[root]:
                order[root] = key
        return order

    def _assign_labels_global_nodes(self, sheet_idx=0):
        net_potential, supply_roots, feed_roots = self._resolve_net_potentials()
        order = self._build_global_net_order()
        fallback_key = (1, 9999, 999999.0, 999999.0)

        groups = {}
        for root in sorted(set(self.net_map.values()),
                           key=lambda r: order.get(r, fallback_key)):
            groups.setdefault(net_potential.get(root, ''), []).append(root)

        for pot, designation in self._DESIGNATED_POTENTIALS.items():
            for root in groups.pop(pot, ()):
                self.net_labels[root] = designation

        ordered_pots = sorted(groups, key=lambda p: (self._potential_rank(p), p))

        family = 1
        for pot in ordered_pots:
            roots = sorted(groups[pot], key=lambda r: order.get(r, fallback_key))
            for i, root in enumerate(roots, 1):
                self.net_labels[root] = f"{family}{i:02d}"
            family += 1

    def _is_destination_component(self, comp):
        """Determina si un componente es un buen candidato para ser el destino de numeración.

        Prioriza motores, contactores, cargas, sensores y terminales,
        evitando fuentes, buses y conectores de barra.
        """
        if not comp:
            return False
        svg = str(getattr(comp, 'svg_file', '') or '').lower()
        tag = self._get_comp_tag(comp)

        # Evitar fuentes y barras de alimentación
        if any(k in svg for k in ('power_supply', 'fase', 'conxn', 'conxn2')):
            return False
        if tag in self.RESERVED_NAMES:
            return False
        if tag in self._GROUND_TAGS:
            return False

        # Priorizar componentes de destino
        if any(k in svg for k in self._DESTINATION_PRIORITY_KEYWORDS):
            return True

        # Terminales numerables (X1, X2, TB1, etc.)
        if re.match(r'^X\d+$', tag) or re.match(r'^TB\d+$', tag):
            return True

        # Componente de control (PLC, etc.)
        if 'plc' in svg:
            return True

        return False

    def _get_destination_tag(self, comp):
        """Obtiene la etiqueta de destino de un componente.

        Devuelve el tag del componente (ej. 'M1', 'K1', 'X1') o un identificador
        basado en la posición si no hay tag reconocible.
        """
        if not comp:
            return ""
        tag = self._get_comp_tag(comp)
        if tag:
            return tag
        # Fallback: usar nombre o tipo
        comp_type = getattr(comp, 'component_type', '') or ''
        if comp_type:
            return comp_type
        return ""

    def _get_physical_terminal_label(self, comp, point_idx):
        """Obtiene el label físico del terminal en el punto dado.

        Usa la lógica existente de la tabla de cableado para traducir el índice
        de punto al label del terminal.
        """
        if not comp:
            return str(point_idx + 1) if point_idx >= 0 else ""

        # Usar la misma lógica que _get_phys_term en wiring_table_generator
        tag = self._get_comp_tag(comp)
        if not tag:
            return str(point_idx + 1) if point_idx >= 0 else ""

        t_data = (getattr(comp, 'label_data', {}) or {}).get('terminals', '')
        if not t_data:
            return str(point_idx + 1) if point_idx >= 0 else ""

        labels = [l.strip() for l in re.split(r'[;,\-]', t_data) if l.strip()]
        pts = getattr(comp, 'conn_points', [])
        if not pts or point_idx >= len(pts):
            return str(point_idx + 1) if point_idx >= 0 else ""

        # Traducir índice al label usando posición absoluta
        rot = getattr(comp, 'rotation', 0)
        angle = math.radians(rot)
        cos_a = math.cos(angle)
        sin_a = math.sin(angle)

        size = getattr(comp, 'size', [0, 0]) or [0, 0]
        abs_pts = []
        for i, p in enumerate(pts):
            # conn_points contiene objetos ConnectionPoint, no diccionarios.
            # Usar atributos evita que la numeración por destino falle al
            # intentar obtener el borne del componente de destino.
            rx, ry = getattr(p, 'x', 0), getattr(p, 'y', 0)
            ax = rx * cos_a - ry * sin_a
            ay = rx * sin_a + ry * cos_a
            abs_pts.append({'i': i, 'x': ax, 'y': ay})

        indexed = sorted(
            abs_pts,
            key=lambda p: (round(p['x'] / 5) * 5, round(p['y'] / 5) * 5)
        )

        for order, pt in enumerate(indexed):
            if pt['i'] == point_idx and order < len(labels):
                return labels[order]
        return str(point_idx + 1) if point_idx >= 0 else ""

    def _assign_labels_by_destination(self, sheet_idx=0):
        """ESTILO: Numeración por Destino.

        Cada red (cable/conexión) recibe un número basado en el componente
        destino al que conduce. El formato es <TAG_DESTINO>-<NUMERO_TERMINAL>
        o simplemente <TAG_DESTINO> si no se identifica terminal.

        Por ejemplo: M1-1, K1-5, X1-3, o solo M1, K1, X1 cuando no hay
        información de terminal disponible.

        La prioridad para elegir el destino es:
        1. El componente de mayor prioridad al final del recorrido (motor, contactor, carga)
        2. El terminal físico numerado (X1-3, etc.)
        3. El tag del componente si no hay terminal
        """
        # 1. Identificar tags de componentes destino (usando tags, no IDs,
        #    para evitar problemas de memoria/objeto)
        dest_tags = set()
        if hasattr(self.app, 'components'):
            for c in self.app.components:
                if c is None:
                    continue
                tag = self._get_comp_tag(c)
                if tag and self._is_destination_component(c):
                    dest_tags.add(tag.lower())  # Almacenar en minúsculas

        # 2. Para cada red (usando los roots de net_map), determinar su destino
        # net_map es un dict: { clave: net_root }.
        # net_labels se clavea por net_root (los valores de net_map).
        # Contador para numeración por posición cuando no hay destino
        fallback_counter = 1
        
        for (c_id, p_idx), net_root in self.net_map.items():
            # Saltar si esta red ya tiene label (por ejemplo, barras reservadas)
            if net_root in self.net_labels and self.net_labels[net_root] in self.RESERVED_NAMES:
                continue

            dest_tag = ""
            dest_term = ""

            # Obtener el componente de esta conexión
            comp = self.comp_map.get(c_id)
            if comp is None:
                continue

            # Revisar el tag del componente de partida
            tag = self._get_comp_tag(comp).lower()
            if tag in dest_tags:
                # Este componente es el destino
                term_label = self._get_physical_terminal_label(comp, p_idx)
                if term_label and term_label not in ('1', str(p_idx + 1)):
                    dest_term = term_label
                dest_tag = self._get_comp_tag(comp)
            else:
                # Revisar otros componentes conectados al mismo root
                for other_key, other_root in self.net_map.items():
                    if other_root != net_root:
                        continue
                    other_c_id = other_key[0]
                    other_comp = self.comp_map.get(other_c_id)
                    if other_comp is None:
                        continue
                    other_tag = self._get_comp_tag(other_comp).lower()
                    if other_tag in dest_tags:
                        other_p_idx = other_key[1]
                        other_term_label = self._get_physical_terminal_label(other_comp, other_p_idx)
                        if other_term_label and other_term_label not in ('1', str(other_p_idx + 1)):
                            dest_term = other_term_label
                        dest_tag = self._get_comp_tag(other_comp)
                        break

            # Formatear el label final
            if dest_tag:
                if dest_term:
                    self.net_labels[net_root] = f"{dest_tag}-{dest_term}"
                else:
                    self.net_labels[net_root] = dest_tag
            else:
                # Sin destino identificado: numeración por posición (bloque D)
                # Usar numeración secuencial simple: D1, D2, D3...
                self.net_labels[net_root] = f"D{fallback_counter}"
                fallback_counter += 1

        # 4. Etiquetar redes de barras reservadas (L1, N, PE, etc.) - ya deberían
        # estar etiquetadas por _assign_labels si corresponden, pero por seguridad
        # las mantenemos como están (no sobrenumerar)
