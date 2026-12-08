# Vendor compatibility and limits

Product documentation, repository behaviour and workstation tests are different kinds of evidence.
A successful local test does not establish Schneider Electric support for an internal API this
project uses.

## Control Expert automation

Control Expert projects are driven through the Unity Developer's Edition (UDE) COM automation
server, `PSBroker.PServerBroker.1`, which is installed with Control Expert. All COM calls run on one
single-threaded apartment worker. Behaviour was developed against Control Expert 14 to 16; other
versions that register the same broker are expected to work but should be checked on a disposable
copy. Hardware and CPU part numbers must match the installed catalogue exactly, and a licence that
lacks a platform fails without a useful error.

The automation interface serves the project database only. It has no live tag access, which is why
live values use Modbus TCP. Simulator downloads require a station of a matching family already
loaded in the simulator.

## Library sets

SCADAPack logic projects store the library set (libset) they were built with. The custom libset
identifier is generated per PC at installation, so a project saved on another PC can fail to link
here: the linker reports `Project/Libset inconsistency` once per library function, the build fails
and the per-section analysis still passes. The server returns this as `error_kind:
libset_inconsistent`. PServer cannot repair it headlessly and this project never updates libraries
automatically. Build on the PC that authored the project, align the libset databases, or update the
libraries in the Logic Editor. `SEMCP_LIBSET_VERSION` defaults to `KEEP`, which keeps the project's
own libset as RemoteConnect does; `LATEST` upgrades it and changes what is built.

## RemoteConnect and the SCADAPack x70 framework

Schneider Electric's *SCADAPack x70 Configuration* manual explains that the x70 DeviceDTM needs
RemoteConnect framework services and is not designed for external third-party FDT 2.1 frames.

This project's C# helper does not implement an independent FDT frame. It runs as an x86 .NET
Framework child process, loads the installed RemoteConnect service assemblies and the vendor
catalogue, and reflects non-public workbook APIs. Reusing those services may satisfy more
dependencies than hosting the DTM in an arbitrary frame, but the manual does not endorse the helper,
its reflection calls or its headless environment. Treat this route as version-sensitive integration
and record the installed RemoteConnect, DTM and framework versions when you accept a result.

The helper is compiled on the workstation into a private temporary directory against the installed
assemblies; no vendor binary is redistributed. `SEMCP_REMOTECONNECT_HOME` selects an installation
explicitly. Without it, the server looks for exact `RemoteConnect` uninstall registrations with an
existing `RuntimeFrame.dll`, then the standard installation directory; several candidates require an
explicit choice.

Vendor code still uses installed catalogues, licensing services and user settings. The server's
path checks control the paths passed to operations; they do not sandbox vendor DLLs or make their
proprietary deserialisation safe for untrusted files. Use trusted project files in a disposable
workspace.

## Configuration, logic and device transfer

RemoteConnect distinguishes offline configuration from changes applied to equipment, and offers an
object bulk-edit workbook (`.xls`) for exchanging configuration. This project therefore verifies a
configuration import through the import feedback, save and reopen, and a native re-export that must
contain every requested change. A logic build checks the logic application. Both checks are needed
when objects and logic variables change together, and neither proves controller behaviour.

A generic Control Expert transfer, M580 DTM operation or simulator workflow is not a SCADAPack x70
commissioning workflow. RemoteConnect online operations (configuration write, download and
communication settings) run only through confirmed tickets.

## Parameter CSV files

Runtime parameter CSV files read by SCADAPack logic are separate from the configuration workbook.
The *SCADAPack Function Blocks Technical Reference* documents that `F_FindFile` searches `/user`
when its `DIR` input is omitted, and that `F_ROPEN` resolves a bare file name against the current
working directory. These are different rules: finding a file through the default search does not
prove that a separate relative open resolves to the same location. Before changing how a project
locates its parameter file, inspect the complete reader logic in a copy.

## Test limits

The unit tests use fakes and synthetic fixtures. They exercise policy, tickets, cancellation, failed
imports, XML entity rejection, schema boundaries, atomic publication and workbook comparison, but
not the vendor software or equipment. Results from a workstation with the vendor software installed
should be reported separately from the unit tests and from manual checks in the vendor user
interface.
