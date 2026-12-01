# Observatory pilot protocol for institutional review

**Status** Proposed for [P1.1](https://github.com/DRAGGON-Lab/ANDES/issues/26). The software candidate is L2. Use involving researcher records requires a separately approved L3 pilot. This protocol supplies a review packet and a custody workflow.

## Population and purpose

Begin with a maintainer-only, opt-in pilot on an explicitly selected project and a defined consent window. Measure workflow friction, evidence readiness, and collection coverage. Treat findings as exploratory. A contributor's records do not support automated academic grading, competency scores, individual performance rankings or disciplinary decisions.

For each grant, the maintainer identifies the project UUID, allowed categories, collector and policy versions, start and end, expected audience, purpose, and retention cutoff. Use the narrowest event families necessary. The proposed maximum retention is 90 days. The effective read and intake expiry is the earlier of the consent end and retention cutoff. The operator records the institutional decision pin and keeps the decision itself in approved custody. A change to project, scope, policy, collector or access rules requires its own reviewed grant.

## Review packet and custody

Ask the institutional reviewer to confirm these details before any live activation.

- Identify the accountable project lead, the operator, who may read records, and the approved researcher contact for requests.
- Review the data flow from the native adapter through in-memory allowlisting, the owner-only archive, and scoped loopback access. List the actual category fields in use. Review inference uncertainty and the risk that identifiers, timestamps or aggregate counts can identify a person.
- Approve the private archive location, host controls, encryption and backup arrangements if applicable, records of access and copying, retention schedule and the procedure for incidents. Verify that project-scoped browser access is sufficient for the pilot audience.
- Specify the pilot end, the final review and disposition of data, and the separate procedure for approving any sanitized export. Retain governance records only for the approved purpose and term.
- Confirm a path for researchers to request access to their records, correction, suspension, withdrawal, deletion, and review of any data-use decision. Explain intended limits for third-party copies or published aggregate findings in the approved participant material.

## Operator response

Suspend intake while investigating an access or scope discrepancy. Verify the actual affected grant and categories with the accountable lead. Revocation hides affected records and dependent results immediately. Preview removal with the exact selection and digest. Check the cascade before applying. Repeated read and report checks verify absence within the authorized scope. The same-grant suppression entry contains a keyed token and expires with the grant. Keep the receipt and request correspondence only in approved governance custody.

A local export or backup becomes a separately controlled copy. Record its custodian, scope, exact bytes or digest, purpose, expiry and recipients. Screen public exports and obtain the required exact-byte approval. Transfer only within approved channels. Respond to deletion or expiry through the custody register, including restored backups. Filesystem snapshots, journal remnants, removable media and storage-level erasure need their own documented treatment. Record any unresolved copy or omission.

## Activation decision

The maintainer supplies an independently reviewed institutional approval for the exact pilot and grant, completes the native and operator checklists, and separately authorizes activation. The MVP evidence establishes software behavior in disposable fixtures. It leaves pilot approval, participant communications and real-data governance with the accountable maintainer.
