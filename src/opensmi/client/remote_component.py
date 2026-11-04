# SPDX-FileCopyrightText: 2026 OpenSMI Contributors
#
# SPDX-License-Identifier: MIT

"""The remote interface for a server-side `BaseMachineryItem`."""

from __future__ import annotations

from collections.abc import Awaitable, Iterable, Mapping
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, ClassVar

from asyncua import ua
from asyncua.common.node import Node
from asyncua.common.subscription import DataChangeNotif
from asyncua.ua.status_codes import StatusCodes
from asyncua.ua.uaerrors import BadServiceUnsupported
from opensmi.core import MachineryItemState, Signal
from opensmi.core.nodesets import SmartFactoryMachineSetNodeIds
from opensmi.core.protocols import UaEvent
from opensmi.core.subscription_manager import UaDataChangeSubscriber, UaEventSubscriber
from opensmi.core.ua_node_util import get_child_without_ns, get_children_browse_names, get_type_definition
from typing_extensions import deprecated, override

from opensmi.client.browse import BrowseFeature, BrowseRule, evaluate_browse_features
from opensmi.client.common import gather
from opensmi.client.errors import UnknownStateError
from opensmi.client.remote_method import RemoteMethod
from opensmi.client.remote_skill import RemoteSkill, RemoteSkillCheck
from opensmi.client.remote_ua_object import RemoteUaObject
from opensmi.client.remote_variable_container import (
    Attributes,
    Identification,
    Monitoring,
    ParameterSet,
)
from opensmi.client.sample import Quality, Sample

if TYPE_CHECKING:
    from opensmi.client.remote_lock import RemoteLock
    from opensmi.client.remote_resource import RemoteResource
    from opensmi.client.remote_server import RemoteServer


@dataclass(slots=True, frozen=True, kw_only=True)
class NotificationEvent:
    """OPC UA notification event data."""

    message: str
    """Human-readable message."""
    severity: int
    """Severity level of the message: 0 - 1000."""
    error_code: str
    """Machine-readable error code. Might be empty"""


_ITEM_STATES: dict[str, MachineryItemState] = {s.value.lower(): s for s in MachineryItemState}


def _parse_item_state(val: str | ua.LocalizedText | None) -> MachineryItemState | None:
    """Parse an OPC UA ``CurrentState`` value into a `MachineryItemState`.

    Ignores case, spaces and underscores (e.g. ``Not Executing`` or ``NOT_EXECUTING``).

    :return: ``None`` for empty values.
    :raise UnknownStateError: for non-empty values not matching any `MachineryItemState`.
    """
    try:
        text = val.Text  # type: ignore[union-attr]
    except AttributeError:
        # some servers ignore the node-set datatype specification and use normal strings instead...
        text = val
    if not text:
        return None
    try:
        return _ITEM_STATES[str(text).replace(" ", "").replace("_", "").lower()]
    except KeyError:
        msg = f"Unknown machinery item state: {text!r}"
        raise UnknownStateError(msg) from None


async def _init_skill(skill: RemoteSkill, *, target_mapping: dict[str, RemoteSkill], key: str) -> None:
    await skill.init()
    await skill.ua_read_type()
    target_mapping[key] = skill


class BaseRemoteComponent(RemoteUaObject["BaseRemoteComponent"], UaDataChangeSubscriber, UaEventSubscriber):
    """The remote interface for a server-side `BaseMachineryItem`."""

    _ua_skill_set_node: Node
    _ua_state_machine_node: Node
    _ua_components: Node

    def __init__(
        self,
        *,
        name: str | ua.LocalizedText,
        ua_node: Node,
        parent: BaseRemoteComponent,
        server: RemoteServer,
        browse_rules: Iterable[BrowseRule] | None,
        ua_type: str | None = None,
        **kwargs,
    ) -> None:
        """*Cooperative* constructor."""
        super().__init__(
            name=name,
            ua_node=ua_node,
            parent=parent,
            server=server,
            browse_rules=browse_rules,
            ua_type=ua_type,
            **kwargs,
        )

        self.skill_set: dict[str, RemoteSkill] = {}
        self.feasibility_check_set: dict[str, RemoteSkill] = {}
        self.precondition_check_set: dict[str, RemoteSkill] = {}
        self.components: dict[str, RemoteComponent] = {}
        self.method_set: dict[str, RemoteMethod] = {}
        self.resources: dict[str, RemoteResource] = {}

        self._current_state = Sample[MachineryItemState](
            status=ua.StatusCode(ua.UInt32(StatusCodes.BadWaitingForInitialData))
        )
        self._ua_current_state: Node | None = None

        self._lock: RemoteLock | None = None

        self.identification = Identification(parent=self, server=server)
        self.monitoring = Monitoring(parent=self, server=server)
        self.attributes = Attributes(parent=self, server=server)
        self.parameter_set = ParameterSet(parent=self, server=server)

        self.status_changed = Signal[BaseRemoteComponent, Sample[MachineryItemState]]()
        """Callback when the current state or its status changed."""
        self.notification_received = Signal[BaseRemoteComponent, NotificationEvent]()

    @property
    def current_state(self) -> MachineryItemState | None:
        """(Cached) Current state of the remote component (may not be up-to-date due to subscription delay).

        Is ``None`` when the component has no OPC UA ``CurrentState`` node (e.g. resources), the server has not
        reported a state yet, or reports a bad status (see `current_state_sample`). Empty or unknown state values are
        ignored, keeping the last valid state.
        """
        return self._current_state.value

    @property
    def current_state_sample(self) -> Sample[MachineryItemState] | None:
        """(Cached) Current state with its status and timestamps.

        Is ``None`` when the component has no OPC UA ``CurrentState`` node (e.g. resources). Has the status
        ``BadWaitingForInitialData`` until the server reported a state.
        """
        if self._ua_current_state is None:
            return None
        return self._current_state

    async def read_current_state(self) -> MachineryItemState | None:
        """Read the current state of the remote component.

        Is ``None`` when the component has no OPC UA ``CurrentState`` node (e.g. resources), or the server reports an
        empty state (yet).

        :raise UnknownStateError: if the server reports a state not matching any `MachineryItemState`.
        """
        if self._ua_current_state is None:
            return None
        return _parse_item_state(await self._ua_current_state.read_value())

    @property
    def name(self) -> str:
        """Return the name of the remote module."""
        return self._name

    @name.setter
    def name(self, value: str | ua.LocalizedText) -> None:
        if isinstance(value, ua.LocalizedText):
            self._name = str(value.Text)
        else:
            self._name = value

    @property
    def type(self) -> str:
        """Return human-readable component type (mainly for UI purposes)."""
        return self._ua_type

    async def _browse_skill(self, ua_node: Node, name: str, segment: str) -> None:
        self.logger.info("Processing skill...", name=name)
        children: dict[str, Node] = {
            str(browse_name.Name): child for child, browse_name in (await get_children_browse_names(ua_node)).items()
        }
        execution = children.pop("SkillExecution", None)
        if execution is None:
            self.logger.warning("Skill without SkillExecution, skipped", name=name, ua_node=str(ua_node.nodeid))
            return

        # the skill first: its checks' paths lie below it, and objects register top-down
        skill = RemoteSkill(
            name=name,
            segment=segment,
            ua_node=execution,
            server=self.server,
            parent=self,
            browse_rules=self.browse_rules,
        )
        tasks: list[Awaitable] = [_init_skill(skill, target_mapping=self.skill_set, key=segment)]
        for check_name, target_mapping in (
            ("FeasibilityCheck", self.feasibility_check_set),
            ("PreconditionCheck", self.precondition_check_set),
        ):
            if (check_node := children.pop(check_name, None)) is not None:
                check = RemoteSkillCheck(
                    skill=skill,
                    name=check_name,
                    segment=check_name,
                    ua_node=check_node,
                    server=self.server,
                    parent=self,
                    browse_rules=self.browse_rules,
                )
                tasks.append(_init_skill(check, target_mapping=target_mapping, key=segment))
        for browse_name, child in children.items():
            self.logger.debug(
                "Found unsupported node in skill node!", ua_node=str(child.nodeid), browse_name=browse_name
            )

        self.init_exceptions.extend(await gather(tasks))

    async def _browse_skill_set(self, ua_node: Node) -> None:
        """Browse all skills in given ``ua_node``."""
        self._ua_skill_set_node = ua_node

        children = await get_children_browse_names(ua_node)
        segments = self._unique_segments(children)
        tasks = (
            self._browse_skill(ua_node=child, name=browse_name.Name, segment=segments[child])
            for child, browse_name in children.items()
        )
        self.init_exceptions.extend(await gather(tasks))

    async def _browse_lock(self, ua_node: Node) -> None:
        """Browse a single lock in given ``ua_node``."""
        from opensmi.client.remote_lock import RemoteLock

        lock = RemoteLock(ua_node=ua_node, server=self.server, parent=self)
        self.init_exceptions.extend(await gather((lock.init(), lock.ua_read_type())))
        self._lock = lock

    async def _browse_component(self, ua_node: Node, *, name: str, segment: str) -> None:
        """Browse a single component in given ``ua_node`` with ``name``."""
        try:
            # TODO(CaHa): enable something like this via setup before browsing
            # class_map = {
            #     "PortType": RemotePort,
            #     "StorageType": RemoteStorage,
            #     "StorageSlotType": RemoteStorageSlot
            # }
            # type_definition = await get_type_definition(ua_component_node)
            #
            # component_class = class_map.get(type_definition, RemoteComponent)
            ua_type = await get_type_definition(ua_node)
            component = RemoteComponent(
                name=name,
                segment=segment,
                ua_node=ua_node,
                parent=self,
                server=self.server,
                browse_rules=self.browse_rules,
                ua_type=ua_type,
            )
            await component.init()
            self.components[segment] = component
        except BaseException as err:
            err.add_note(f"Failed to initialize component {name} @ {ua_node.nodeid.to_string()}")
            raise

    async def _browse_components(self, ua_node: Node) -> None:
        """Browse all components in given ``ua_node``."""
        children = await get_children_browse_names(ua_node)
        segments = self._unique_segments(children)
        tasks = (
            self._browse_component(child, name=browse_name.Name, segment=segments[child])
            for child, browse_name in children.items()
        )
        self.init_exceptions.extend(await gather(tasks))

    async def _browse_resource(self, ua_node: Node, *, name: str, segment: str) -> None:
        """Browse a single resource in given ``ua_node`` with ``name``."""
        from opensmi.client.remote_resource import RemoteResource  # prevent circular import

        try:
            resource = RemoteResource(
                name=name,
                segment=segment,
                ua_node=ua_node,
                server=self.server,
                parent=self,
                browse_rules=self.browse_rules,
            )
            await resource.init()
            await resource.ua_read_type()
            self.resources[segment] = resource
        except BaseException as err:
            err.add_note(f"Failed to initialize resource {name} @ {ua_node.nodeid.to_string()}")
            raise

    async def _browse_resources(self, ua_node: Node) -> None:
        """Browse all resources in given ``ua_node``."""
        children = await get_children_browse_names(ua_node)
        segments = self._unique_segments(children)
        tasks = (
            self._browse_resource(child, name=browse_name.Name, segment=segments[child])
            for child, browse_name in children.items()
        )
        self.init_exceptions.extend(await gather(tasks))

    async def _init_machinery_building_blocks_handle_node(
        self,
        ua_node: Node,
        browse_name: ua.QualifiedName,
        evaluated_browse_features: BrowseFeature,
    ) -> bool:
        """Handle child node found during browsing our machinery building blocks OPC UA node.

        :return: ``True`` if handled, ``False`` otherwise.
        """
        return False

    async def _browse_machinery_building_blocks(self, ua_node: Node, evaluated_browse_features: BrowseFeature) -> None:
        for child, browse_name in (await get_children_browse_names(ua_node)).items():
            match browse_name.Name:
                case "MachineryItemState":
                    self._ua_current_state = await child.get_child("CurrentState")  # no namespace index
                    await self.server.subscription_manager.subscribe_data_change(
                        handler=self, nodes=self._ua_current_state
                    )
                case _:
                    if not await self._init_machinery_building_blocks_handle_node(
                        child, browse_name, evaluated_browse_features
                    ):
                        self.logger.debug("Found unsupported machinery building block", browse_name=browse_name)

    async def _browse_method(self, ua_node: Node, *, name: str, segment: str) -> None:
        """Browse a single method in given ``ua_node`` with ``name``."""
        try:
            method = RemoteMethod(
                name=name,
                segment=segment,
                ua_node=ua_node,
                server=self.server,
                parent=self,
                browse_rules=self.browse_rules,
            )
            await method.init()
            await method.ua_read_type()
            self.method_set[segment] = method
        except BaseException as err:
            err.add_note(f"Failed to initialize method {name} @ {ua_node.nodeid.to_string()}")
            raise

    async def _browse_methods(self, ua_node: Node) -> None:
        """Browse all methods in given ``ua_node``."""
        children = await get_children_browse_names(ua_node)
        segments = self._unique_segments(children)
        tasks = (
            self._browse_method(child, name=browse_name.Name, segment=segments[child])
            for child, browse_name in children.items()
        )
        self.init_exceptions.extend(await gather(tasks))

    async def _setup_notification(self, ua_node: Node) -> None:
        try:
            await self.server.subscription_manager.subscribe_event(
                self, ua_node, event_types=[self.server.ua_get_node_id(SmartFactoryMachineSetNodeIds.AlertType)]
            )
        except BadServiceUnsupported:
            # legacy (v4 server)
            try:
                ua_messages = await get_child_without_ns(ua_node, browse_name="Messages")
                await self.server.subscription_manager.subscribe_event(self, ua_messages)
            except Exception as err:
                self.logger.warning("Failed to setup notification", reason=err, ua_node=ua_node.nodeid.to_string())

    @override
    async def _init(self) -> None:  # noqa: C901
        """Set up all subscriptions for all subcomponents and itself."""
        await super()._init()

        evaluated_browse_features = evaluate_browse_features(self.browse_rules, self.path)
        self.logger.info("Browsing Component", evaluated_browse_features=evaluated_browse_features)

        tasks: list[Awaitable] = []
        for child, browse_name in (await get_children_browse_names(self.ua_node)).items():
            match browse_name.Name:
                case "Lock":
                    if BrowseFeature.LOCK in evaluated_browse_features:
                        tasks.append(self._browse_lock(child))
                    else:
                        self.logger.info("Skipped browsing lock...")
                case "SkillSet":
                    if BrowseFeature.SKILL_SET in evaluated_browse_features:
                        tasks.append(self._browse_skill_set(child))
                    else:
                        self.logger.info("Skipped browsing skill set...")
                case "Notification":
                    tasks.append(self._setup_notification(child))
                case "Identification":
                    if BrowseFeature.IDENTIFICATION in evaluated_browse_features:
                        self.identification.ua_node = child
                        tasks.append(self.identification.init())
                    else:
                        self.logger.info("Skipped browsing identification...")
                case "Attributes":
                    if BrowseFeature.ATTRIBUTES in evaluated_browse_features:
                        self.attributes.ua_node = child
                        tasks.append(self.attributes.init())
                    else:
                        self.logger.info("Skipped browsing attributes...")
                case "Monitoring":
                    if BrowseFeature.MONITORING in evaluated_browse_features:
                        self.monitoring.ua_node = child
                        tasks.append(self.monitoring.init())
                    else:
                        self.logger.info("Skipped browsing monitoring...")
                case "ParameterSet":
                    if BrowseFeature.PARAMETER_SET in evaluated_browse_features:
                        self.parameter_set.ua_node = child
                        tasks.append(self.parameter_set.init())
                    else:
                        self.logger.info("Skipped browsing parameter set...")
                case "Components":
                    if BrowseFeature.COMPONENTS in evaluated_browse_features:
                        tasks.append(self._browse_components(child))
                    else:
                        self.logger.info("Skipped browsing sub-components...")
                case "Resources":
                    if BrowseFeature.RESOURCES in evaluated_browse_features:
                        tasks.append(self._browse_resources(child))
                    else:
                        self.logger.info("Skipped browsing resources...")
                case "MachineryBuildingBlocks":
                    tasks.append(self._browse_machinery_building_blocks(child, evaluated_browse_features))
                case "MethodSet":
                    if BrowseFeature.METHOD_SET in evaluated_browse_features:
                        tasks.append(self._browse_methods(child))
                    else:
                        self.logger.info("Skipped browsing method set...")
                case _:
                    self.logger.warning("Found unhandled child node!", node_id=child.nodeid.to_string())

        tasks.append(self.ua_read_type())
        self.init_exceptions.extend(await gather(tasks))

        # Batch subscribe to data changes
        subscribers = []
        for container in (self.monitoring, self.attributes, self.parameter_set, self.identification):
            subscribers.extend([(var, var.ua_node) for var in container])
        await self.server.subscription_manager.subscribe_data_change_batch(subscribers)

    @override
    async def ua_on_event(self, ua_event: UaEvent) -> None:
        """Handle "message" event notifications."""
        if ua_event.Message.Text is None:
            self.logger.warning("Received OPC UA event with no message text!", ua_event=ua_event)
            return

        text = ua_event.Message.Text
        error_code = getattr(ua_event, "ErrorCode", None)
        if error_code is None and "|||" in text:  # fallback for servers that still append the code; remove later
            text, error_code = text.split("|||", maxsplit=1)

        self.logger.debug("Received OPC UA event", text=text, severity=ua_event.Severity, error_code=error_code)

        notification = NotificationEvent(message=text, severity=ua_event.Severity, error_code=error_code or "")
        await self.notification_received.send(self, notification)

    @override
    async def ua_on_data_change(self, node: Node, val: Any, data: DataChangeNotif) -> None:
        # we only subscribed to one node
        try:
            new_sample = Sample.from_data_value(
                data.monitored_item.Value, lambda variant: _parse_item_state(variant.Value)
            )
        except UnknownStateError:
            self.logger.warning("Received unknown machinery item state, ignoring!", state=val)
            return
        if new_sample.value is None and new_sample.quality is not Quality.BAD:
            return  # empty value: keep the last valid state

        old_sample = self._current_state
        self._current_state = new_sample
        if new_sample.value == old_sample.value and new_sample.status == old_sample.status:
            return  # e.g. only a new timestamp
        await self.status_changed.send(self, new_sample)

    @deprecated("Please use parameter_set.read_all() instead.")
    async def read_parameters(self) -> Mapping[str, Any]:
        """Read all parameter set variables."""
        return await self.parameter_set.read_all()

    @deprecated("Please use parameter_set.write_all() instead.")
    async def write_parameters(self, parameters: Mapping[str, Any]) -> None:
        """Write given parameter set variables."""
        await self.parameter_set.write_all(parameters)

    @deprecated("Please use monitoring.read_all() instead.")
    async def read_monitoring(self) -> Mapping[str, Any]:
        """Read all parameter set variables."""
        return await self.monitoring.read_all()


class RemoteComponent(BaseRemoteComponent):
    """The remote interface for a server-side `BaseComponent`."""

    _folder: ClassVar[str | None] = "Components"

    @property
    def lock(self) -> RemoteLock | None:
        """Return the remote lock instance if it exists. Is optional for components."""
        return self._lock
