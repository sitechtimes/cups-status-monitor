import asyncio
from datetime import datetime

from cups_status_monitor.lib.connectivity import (
    extract_host,
    scan_connectivity,
)
from cups_status_monitor.lib.ipp_status import get_ipp_status
from cups_status_monitor.lib.monitor import PrinterScanner
from cups_status_monitor.lib.types import (
    ClassData,
    ClassState,
    PrinterData,
    PrinterState,
    PrinterStatus,
)


class Server:
    scanner = PrinterScanner()
    """The shared printer scanner instance."""

    printers: list[PrinterData] = []
    """The cached printer information shared between requests."""
    printers_last_updated: datetime | None = None
    """The timestamp of the last recorded printer fetch."""

    classes: list[ClassData] = []
    """The cached printer class data shared between requests."""
    classes_last_updated: datetime | None = None
    """The timestamp of the last recorded class fetch."""

    @classmethod
    async def fetch_printer_data(cls) -> list[PrinterData]:
        # scan_printers() is a blocking CUPS call, so keep it off the event loop
        discovered_printers = await asyncio.to_thread(cls.scanner.scan_printers)

        async def collect(printer: dict) -> PrinterData:
            attributes = printer.get("attributes", {})

            uri = attributes.get("device-uri", "")
            host = extract_host(uri) if uri else ""

            status = PrinterStatus()

            # check if the printer can be reached via the network
            if host:
                try:
                    status.protocols = await scan_connectivity(host)
                    status.reachable = any(status.protocols.values())
                except Exception as exception:
                    status.messages.append(
                        f"Failed to verify printer connectivity: {exception}."
                    )

            # get status from IPP
            if status.reachable and uri:
                try:
                    ipp_status = await asyncio.to_thread(
                        get_ipp_status,
                        uri,
                    )

                    ipp_status.protocols = status.protocols
                    ipp_status.reachable = True

                    status = ipp_status
                except Exception as exception:
                    status.messages.append(
                        f"Failed to retrieve printer status over IPP: {exception}."
                    )
            elif not status.reachable:
                status.state = PrinterState.UNREACHABLE
                failed = [
                    name
                    for name, reachable in status.protocols.items()
                    if not reachable
                ]
                status.messages.append(
                    f"No response on the following endpoints: {', '.join(failed)}."
                )

            return PrinterData(
                name=printer.get("name", ""),
                model=attributes.get("printer-make-and-model", ""),
                location=attributes.get("printer-location", ""),
                uri=uri,
                status=status,
            )

        return await asyncio.gather(
            *(collect(printer) for printer in discovered_printers)
        )

    @classmethod
    async def refresh_printer_cache(cls) -> list[PrinterData]:
        cls.printers = await cls.fetch_printer_data()
        cls.printers_last_updated = datetime.now()  # update last synced time
        return cls.printers

    @classmethod
    async def fetch_class_data(cls) -> list[ClassData]:
        """
        Create the class data with each member printer sorted into online or offline.

        There are three possible states for each class:
            - Online: All member printers are reachable.
            - Partially Online: Some, but not all, member printers are reachable.
            - Offline: No member printers are reachable.

        Returns:
            list[dict]: The list of classes with the name, status, online printers, and offline printers.
        """

        discovered_classes = await asyncio.to_thread(cls.scanner.scan_classes)

        # reuse the printer check
        # also refreshes printer list globally
        printers = await cls.refresh_printer_cache()
        reachable_by_name = {
            printer.name: printer.status.reachable for printer in printers
        }

        class_data: list[ClassData] = []

        for klass in discovered_classes:
            online_printers: list[str] = []
            offline_printers: list[str] = []

            for printer_name in klass.get("printers", []):
                # members that CUPS lists but the scan didn't return count as offline
                if reachable_by_name.get(printer_name, False):
                    online_printers.append(printer_name)
                else:
                    offline_printers.append(printer_name)

            if online_printers and not offline_printers:
                status = ClassState.ONLINE
            elif online_printers:
                status = ClassState.PARTIALLY_ONLINE
            else:
                status = ClassState.OFFLINE  # includes empty classes

            class_data.append(
                ClassData(
                    name=klass.get("name", ""),
                    status=status,
                    online_printers=online_printers,
                    offline_printers=offline_printers,
                )
            )

        return class_data

    @classmethod
    async def refresh_class_cache(cls) -> list[ClassData]:
        cls.classes = await cls.fetch_class_data()
        cls.classes_last_updated = datetime.now()
        return cls.classes
