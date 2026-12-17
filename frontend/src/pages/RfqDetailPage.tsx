import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { ArrowLeft, Award, Download, Plus, Send } from "lucide-react";
import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useNavigate, useParams } from "react-router-dom";
import { PageHeading } from "@/components/Shell";
import { ErrorState, LoadingBlock, Spinner, StatusChip, TabList, TabPanel, Tabs, useToast } from "@/components/ui";
import { api, errorMessage } from "@/lib/api";
import { PERM } from "@/lib/permissions";
import { useAuth } from "@/lib/session";
import type { Comparison, Extraction, Page, RFQDetail } from "@/lib/types";
import { ApprovalBar } from "./rfq/ApprovalBar";
import { awardBlocker } from "./rfq/awardReadiness";
import { ComparisonMatrix } from "./rfq/ComparisonMatrix";
import { ExtractionsTab } from "./rfq/ExtractionsTab";
import { MessagesTab } from "./rfq/MessagesTab";
import { NegotiationPanel } from "./rfq/NegotiationPanel";
import { OverviewTab } from "./rfq/OverviewTab";
import { RecordOfferDrawer } from "./rfq/RecordOfferDrawer";
import { VerificationDrawer } from "./rfq/VerificationDrawer";
import { downloadComparison } from "./rfq/downloadComparison";

/** One RFQ: its lines, the offers that came back, the comparison, the negotiation and the messages. */
export default function RfqDetailPage() {
  const { id = "" } = useParams();
  const { t } = useTranslation();
  const { can } = useAuth();
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const [tab, setTab] = useState("overview");
  const [verifying, setVerifying] = useState<Extraction | null>(null);
  const [recordingOffer, setRecordingOffer] = useState(false);

  const rfq = useQuery({ queryKey: ["rfq", id], queryFn: () => api.get<RFQDetail>(`/api/v1/rfqs/${id}`) });
  const comparison = useQuery({ queryKey: ["comparison", id], queryFn: () => api.get<Comparison>(`/api/v1/rfqs/${id}/comparison`) });
  const extractions = useQuery({
    queryKey: ["extractions", id],
    queryFn: () => api.get<Page<Extraction>>(`/api/v1/extractions?rfq_id=${id}&page_size=50`),
  });

  const refresh = async () => {
    await Promise.all([
      queryClient.invalidateQueries({ queryKey: ["rfq", id] }),
      queryClient.invalidateQueries({ queryKey: ["comparison", id] }),
      queryClient.invalidateQueries({ queryKey: ["extractions", id] }),
      queryClient.invalidateQueries({ queryKey: ["board"] }),
    ]);
  };

  const dispatch = useMutation({
    mutationFn: () => api.post(`/api/v1/rfqs/${id}/dispatch`),
    onSuccess: async () => {
      toast.push(t("rfqs.dispatch"), "ok");
      await refresh();
    },
    onError: (error) => toast.push(errorMessage(error), "danger"),
  });

  if (rfq.isLoading) return <LoadingBlock rows={8} />;
  if (rfq.error || !rfq.data) return <ErrorState message={errorMessage(rfq.error)} onRetry={() => void rfq.refetch()} />;

  const data = rfq.data;
  const offers = comparison.data?.columns ?? [];
  // «جاهز للترسية» is a claim about this RFQ, so it is only made when the screen can back it: an
  // offer came back, no award is recorded, the request is still open, and this person is allowed to
  // start the approval chain. The action moves to the comparison and does nothing else - the chain
  // itself starts from that tab's Request approval.
  const awardHold = awardBlocker({
    status: data.status,
    comparison: comparison.data,
    comparisonLoading: comparison.isLoading,
    offers: data.offers ?? [],
    canRequestApproval: can(PERM.comparisonRead) && can(PERM.rfqUpdate),
  });

  return (
    <div className="space-y-4">
      <div className="flex items-center gap-2 text-xs text-ink-muted">
        <button type="button" className="inline-flex items-center gap-1 hover:text-ink" onClick={() => navigate("/rfqs")}>
          <ArrowLeft className="size-3 rtl:rotate-180" aria-hidden /> {t("rfqs.title")}
        </button>
      </div>
      <PageHeading
        title={`${data.code} · ${data.title}`}
        subtitle={`${data.pr?.code ?? ""} · ${t("rfqs.fields.mode")}: ${t(`rfqs.modes.${data.mode}`)}`}
        actions={
          <>
            <StatusChip status={data.status} />
            {awardHold === null && tab !== "comparison" ? (
              <button type="button" className="btn-primary" onClick={() => setTab("comparison")}>
                <Award className="size-4" aria-hidden /> {t("rfqs.readyToAward")}
              </button>
            ) : null}
            {data.status === "draft" ? (
              <button type="button" className="btn-primary" onClick={() => dispatch.mutate()} disabled={dispatch.isPending}>
                {dispatch.isPending ? <Spinner /> : <Send className="size-4" aria-hidden />} {t("rfqs.dispatch")}
              </button>
            ) : null}
            {/* A quote that arrived by phone or in a mailbox the platform does not read has no reply
                to parse, and without this the buyer has to hand-build data before a demo can show a
                comparison. It is offered only while the RFQ is still buying. */}
            {["sent", "replied", "negotiating"].includes(data.status) && can(PERM.offerVerify) ? (
              <button type="button" className="btn-secondary" onClick={() => setRecordingOffer(true)}>
                <Plus className="size-4" aria-hidden /> {t("rfqs.recordOffer")}
              </button>
            ) : null}
            <button
              type="button"
              className="btn-secondary"
              disabled={offers.length === 0}
              onClick={() => {
                if (comparison.data) downloadComparison(comparison.data, `${data.code}-comparison.csv`);
              }}
              title={offers.length === 0 ? t("common.empty") : t("common.export")}
            >
              <Download className="size-4" aria-hidden /> {t("common.export")}
            </button>
          </>
        }
      />

      <Tabs value={tab} onValueChange={setTab}>
        <TabList
          items={[
            { value: "overview", label: t("common.details") },
            { value: "comparison", label: `${t("rfqs.comparison")} (${offers.length})` },
            { value: "negotiation", label: t("rfqs.negotiation") },
            { value: "extractions", label: t("agents.verification") },
            { value: "messages", label: t("rfqs.messages") },
          ]}
        />
        <TabPanel value="overview">
          <OverviewTab data={data} onRefresh={refresh} />
        </TabPanel>

        <TabPanel value="comparison">
          <ComparisonMatrix data={comparison.data} loading={comparison.isLoading} error={comparison.error} onRetry={() => void comparison.refetch()} />
          <ApprovalBar rfq={data} offers={offers} onDone={() => void refresh()} />
        </TabPanel>

        <TabPanel value="negotiation">
          <NegotiationPanel rfq={data} offers={offers} onDone={() => void refresh()} />
        </TabPanel>

        <TabPanel value="extractions">
          <ExtractionsTab extractions={extractions.data} onVerify={setVerifying} />
        </TabPanel>

        <TabPanel value="messages">
          <MessagesTab data={data} />
        </TabPanel>
      </Tabs>

      <RecordOfferDrawer
        rfq={data}
        open={recordingOffer}
        onClose={() => setRecordingOffer(false)}
        onRecorded={refresh}
      />

      <VerificationDrawer
        extraction={verifying}
        onClose={() => setVerifying(null)}
        onSaved={async () => {
          await refresh();
          setVerifying(null);
        }}
      />
    </div>
  );
}
