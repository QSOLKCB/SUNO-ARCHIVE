"""Offline acquisition recovery annotations, never a provider retry path."""
from . import ledger, preservation
from .observatory import canonical_id
from .vault import now

def require(conn):
    if conn.execute("PRAGMA user_version").fetchone()[0]<7:
        raise ValueError("run migrate before recovery")

def abandon_local(vault,attempt,reason,*,approved=False):
    if approved is not True:
        raise ValueError("confirm that the local operation has stopped")
    canonical_id(attempt)
    ledger.text(reason,limit=1024)
    with ledger.transaction(vault) as conn:
        require(conn)
        row=preservation.get_attempt(conn,attempt)
        if row["mode"]!="owner_handoff" or row["state"]!="local_in_flight":
            raise ValueError("only an interrupted local handoff can be abandoned")
        if conn.execute("SELECT 1 FROM acquisition_receipts WHERE attempt_id=?",(attempt,)).fetchone():
            raise ValueError("preserved attempt cannot be abandoned")
        data={"attempt_id":attempt,"disposition":"LOCAL_ABANDONED","reason":reason,"recorded_at":now()}
        conn.execute("INSERT INTO recovery_notes VALUES (?,?,?,?,?)",
                     (attempt,data["disposition"],reason,data["recorded_at"],ledger.checksum(data)))
        return data

def report(vault):
    with ledger.transaction(vault,write=False) as conn:
        require(conn)
        rows=[]
        for row in conn.execute("SELECT a.id,a.song_id,a.format,a.mode,a.state,a.confirmed,a.credit_quote,"
                                "n.disposition,n.reason,n.recorded_at,r.receipt FROM acquisition_attempts a "
                                "LEFT JOIN recovery_notes n ON n.attempt_id=a.id "
                                "LEFT JOIN acquisition_receipts r ON r.attempt_id=a.id ORDER BY a.created_at,a.id"):
            item=dict(row); receipt=item.pop("receipt")
            if item["disposition"]=="LOCAL_ABANDONED": disposition="LOCAL_ABANDONED"
            elif row["state"]=="preserved": disposition="COMPLETED_ACQUISITION"
            elif row["state"]=="local_in_flight": disposition="INTERRUPTED_OR_ACTIVE_LOCAL_HANDOFF"
            elif row["state"]=="permission_denied": disposition="DEFINITIVE_REJECTION_RECORDED"
            elif row["state"] in ("initial_in_flight","confirm_in_flight","ambiguous"): disposition="AMBIGUOUS_PROVIDER_INVOCATION"
            elif row["state"]=="integrity_failed": disposition="INTEGRITY_FAILURE"
            elif row["state"]=="transfer_failed": disposition="TRANSFER_FAILURE"
            else: disposition="UNRESOLVED_ACQUISITION"
            # Prior receipts distinguish quotes and confirmation from actual allocation.
            import json
            item["effective_disposition"]=disposition
            item["observed_credit_delta"]=json.loads(receipt).get("observed_credit_delta") if receipt else None
            item["retry_authorized"]=False
            rows.append(item)
        return {"live_acquisition":"LIVE_ACQUISITION_UNQUALIFIED","attempts":rows}

def verify_notes(conn):
    errors=[]
    for row in conn.execute("SELECT n.*,a.mode,a.state FROM recovery_notes n "
                            "LEFT JOIN acquisition_attempts a ON a.id=n.attempt_id"):
        try:
            data={k:row[k] for k in ("attempt_id","disposition","reason","recorded_at")}
            if (row["mode"]!="owner_handoff" or row["state"] not in ("local_in_flight","integrity_failed")
                    or row["disposition"]!="LOCAL_ABANDONED" or ledger.checksum(data)!=row["checksum"]):
                raise ValueError("invalid recovery note")
            ledger.text(row["reason"],limit=1024)
        except (ValueError,TypeError,KeyError):
            errors.append({"kind":"recovery_note_integrity","attempt_id":row["attempt_id"]})
    return errors

COMMANDS={"recovery-report","abandon-local"}
def add_commands(commands):
    commands.add_parser("recovery-report")
    a=commands.add_parser("abandon-local")
    a.add_argument("attempt"); a.add_argument("--reason",required=True)
    a.add_argument("--owner-confirmed-stopped",action="store_true")

def dispatch(vault,args):
    if args.command=="recovery-report": return report(vault)
    return abandon_local(vault,args.attempt,args.reason,approved=args.owner_confirmed_stopped)
