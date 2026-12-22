-- Bản sao DDL schema ai của đội AI (máy chủ 10.0.0.73:5441, lấy ngày 21/12/2026 bằng be_reader).
-- CHỈ dùng cho DB thử ở máy và pytest. Trên máy chủ chung, schema ai do đội AI tạo và giữ.
-- ai.seq_counter: be_reader không đọc được nên tự viết lại theo \d.
--
-- PostgreSQL database dump
--


-- Dumped from database version 15.13 (Debian 15.13-1.pgdg110+1)
-- Dumped by pg_dump version 18.3 (Ubuntu 18.3-1.pgdg24.04+1)

SET statement_timeout = 0;
SET lock_timeout = 0;
SET idle_in_transaction_session_timeout = 0;
SET client_encoding = 'UTF8';
SET standard_conforming_strings = on;
SET check_function_bodies = false;
SET xmloption = content;
SET client_min_messages = warning;
SET row_security = off;

--
-- Name: ai; Type: SCHEMA; Schema: -; Owner: -
--

CREATE SCHEMA IF NOT EXISTS ai;


--
-- Name: event_version_append_only(); Type: FUNCTION; Schema: ai; Owner: -
--

CREATE FUNCTION ai.event_version_append_only() RETURNS trigger
    LANGUAGE plpgsql
    AS $$
BEGIN
    RAISE EXCEPTION 'ai.event_version is append-only: add a new version instead of %', TG_OP;
END $$;


SET default_tablespace = '';

SET default_table_access_method = heap;

--
-- Name: dma_status; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.dma_status (
    company_id uuid NOT NULL,
    dma_id uuid NOT NULL,
    analysed_until timestamp with time zone,
    data_status text NOT NULL,
    insufficient_reason text,
    run_id bigint NOT NULL,
    updated_at timestamp with time zone DEFAULT now() NOT NULL,
    CONSTRAINT dma_status_data_status_check CHECK ((data_status = ANY (ARRAY['OK'::text, 'INSUFFICIENT'::text]))),
    CONSTRAINT dma_status_insufficient_reason_check CHECK ((insufficient_reason = ANY (ARRAY['MISSING'::text, 'STUCK'::text, 'INLET_OUTLET_MISSING'::text, 'MAPPING_CHANGED'::text])))
);


--
-- Name: event_version; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.event_version (
    company_id uuid NOT NULL,
    event_code text NOT NULL,
    version integer NOT NULL,
    run_id bigint NOT NULL,
    changed_at timestamp with time zone DEFAULT now() NOT NULL,
    change_reason text NOT NULL,
    dma_id uuid NOT NULL,
    meter_codes text[] DEFAULT '{}'::text[] NOT NULL,
    kind text NOT NULL,
    stream text NOT NULL,
    status text NOT NULL,
    started_at_est timestamp with time zone NOT NULL,
    detected_at timestamp with time zone NOT NULL,
    close_suggested_at timestamp with time zone,
    ended_at timestamp with time zone,
    retracted_at timestamp with time zone,
    excess_m3h double precision,
    lost_m3 double precision,
    trend text,
    urgent boolean DEFAULT false NOT NULL,
    severity_reasons text[] DEFAULT '{}'::text[] NOT NULL,
    confidence text NOT NULL,
    confidence_reasons text[] DEFAULT '{}'::text[] NOT NULL,
    detected_by text[] DEFAULT '{}'::text[] NOT NULL,
    op_log_overlap text[] DEFAULT '{}'::text[] NOT NULL,
    note text,
    data_basis text DEFAULT 'FULL'::text NOT NULL,
    CONSTRAINT event_version_change_reason_check CHECK ((change_reason = ANY (ARRAY['NEW'::text, 'UPDATE'::text, 'TYPE_TO_LEAK'::text, 'TYPE_TO_EXPLAINED'::text, 'CLOSE_SUGGESTED'::text, 'RESUMED'::text, 'ENDED'::text, 'ENDED_BY_CLOSURE'::text, 'RETRACTED'::text, 'UNRETRACTED'::text, 'MERGED'::text, 'URGENT'::text, 'NOT_REDUCED_AFTER_REPAIR'::text, 'LATE_DATA'::text, 'METHOD_CHANGE'::text]))),
    CONSTRAINT event_version_confidence_check CHECK ((confidence = ANY (ARRAY['HIGH'::text, 'MEDIUM'::text, 'LOW'::text]))),
    CONSTRAINT event_version_data_basis_check CHECK ((data_basis = ANY (ARRAY['FULL'::text, 'PARTIAL'::text]))),
    CONSTRAINT event_version_kind_check CHECK ((kind = ANY (ARRAY['LEAK'::text, 'EXPLAINED'::text, 'DATA_ERROR'::text]))),
    CONSTRAINT event_version_status_check CHECK ((status = ANY (ARRAY['ONGOING'::text, 'CLOSE_SUGGESTED'::text, 'ENDED'::text, 'RETRACTED'::text]))),
    CONSTRAINT event_version_stream_check CHECK ((stream = ANY (ARRAY['NIGHT'::text, 'DAY15'::text, 'BOTH'::text]))),
    CONSTRAINT event_version_trend_check CHECK ((trend = ANY (ARRAY['RISING'::text, 'STABLE'::text, 'FALLING'::text])))
);


--
-- Name: method; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.method (
    company_id uuid NOT NULL,
    method_version text NOT NULL,
    created_at timestamp with time zone DEFAULT now() NOT NULL,
    is_current boolean DEFAULT false NOT NULL,
    description text,
    params jsonb DEFAULT '{}'::jsonb NOT NULL,
    rules jsonb DEFAULT '[]'::jsonb NOT NULL
);


--
-- Name: normal_profile; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.normal_profile (
    company_id uuid NOT NULL,
    meter_code text,
    dma_id uuid,
    quantity text NOT NULL,
    day_type text NOT NULL,
    slot_start time without time zone NOT NULL,
    period text,
    period_name text,
    normal double precision NOT NULL,
    lower double precision NOT NULL,
    upper double precision NOT NULL,
    n_samples integer NOT NULL,
    learned_from timestamp with time zone NOT NULL,
    learned_to timestamp with time zone NOT NULL,
    valid_from timestamp with time zone NOT NULL,
    valid_to timestamp with time zone,
    method_version text NOT NULL,
    run_id bigint NOT NULL,
    CONSTRAINT normal_profile_check CHECK (((meter_code IS NULL) <> (dma_id IS NULL))),
    CONSTRAINT normal_profile_day_type_check CHECK ((day_type = ANY (ARRAY['WEEKDAY'::text, 'WEEKEND'::text, 'ALL'::text]))),
    CONSTRAINT normal_profile_quantity_check CHECK ((quantity = ANY (ARRAY['flow'::text, 'pressure'::text])))
);


--
-- Name: run; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.run (
    company_id uuid NOT NULL,
    run_id bigint NOT NULL,
    seq bigint,
    kind text NOT NULL,
    data_until timestamp with time zone NOT NULL,
    status text DEFAULT 'RUNNING'::text NOT NULL,
    started_at timestamp with time zone DEFAULT now() NOT NULL,
    finished_at timestamp with time zone,
    dma_failed jsonb DEFAULT '[]'::jsonb NOT NULL,
    method_version text,
    CONSTRAINT run_check CHECK (((status = 'RUNNING'::text) = (seq IS NULL))),
    CONSTRAINT run_kind_check CHECK ((kind = ANY (ARRAY['DETECT'::text, 'RECOMPUTE'::text, 'TRAIN'::text]))),
    CONSTRAINT run_status_check CHECK ((status = ANY (ARRAY['RUNNING'::text, 'SUCCEEDED'::text, 'PARTIAL'::text, 'FAILED'::text])))
);


--
-- Name: COLUMN run.dma_failed; Type: COMMENT; Schema: ai; Owner: -
--

COMMENT ON COLUMN ai.run.dma_failed IS '[{dma_id, error: NO_DATA|MAPPING_INVALID|INTERNAL}]';


--
-- Name: run_run_id_seq; Type: SEQUENCE; Schema: ai; Owner: -
--

ALTER TABLE ai.run ALTER COLUMN run_id ADD GENERATED ALWAYS AS IDENTITY (
    SEQUENCE NAME ai.run_run_id_seq
    START WITH 1
    INCREMENT BY 1
    NO MINVALUE
    NO MAXVALUE
    CACHE 1
);


--
-- Name: series; Type: TABLE; Schema: ai; Owner: -
--

CREATE TABLE ai.series (
    company_id uuid NOT NULL,
    meter_code text,
    dma_id uuid,
    quantity text DEFAULT 'flow'::text NOT NULL,
    grain text NOT NULL,
    ts timestamp with time zone NOT NULL,
    value double precision,
    normal double precision,
    lower double precision,
    upper double precision,
    fixed_lower double precision,
    fixed_upper double precision,
    ref_normal double precision,
    is_anomaly boolean DEFAULT false NOT NULL,
    event_code text,
    enough_data boolean DEFAULT true NOT NULL,
    run_id bigint NOT NULL,
    CONSTRAINT series_check CHECK (((meter_code IS NULL) <> (dma_id IS NULL))),
    CONSTRAINT series_grain_check CHECK ((grain = ANY (ARRAY['15m'::text, 'night'::text]))),
    CONSTRAINT series_quantity_check CHECK ((quantity = ANY (ARRAY['flow'::text, 'pressure'::text])))
);


--
-- Name: v_event; Type: VIEW; Schema: ai; Owner: -
--

CREATE VIEW ai.v_event AS
 SELECT DISTINCT ON (event_version.company_id, event_version.event_code) event_version.company_id,
    event_version.event_code,
    event_version.version,
    event_version.run_id,
    event_version.changed_at,
    event_version.change_reason,
    event_version.dma_id,
    event_version.meter_codes,
    event_version.kind,
    event_version.stream,
    event_version.status,
    event_version.started_at_est,
    event_version.detected_at,
    event_version.close_suggested_at,
    event_version.ended_at,
    event_version.retracted_at,
    event_version.excess_m3h,
    event_version.lost_m3,
    event_version.trend,
    event_version.urgent,
    event_version.severity_reasons,
    event_version.confidence,
    event_version.confidence_reasons,
    event_version.detected_by,
    event_version.op_log_overlap,
    event_version.note,
    event_version.data_basis
   FROM ai.event_version
  ORDER BY event_version.company_id, event_version.event_code, event_version.version DESC;


--
-- Name: dma_status dma_status_pkey; Type: CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.dma_status
    ADD CONSTRAINT dma_status_pkey PRIMARY KEY (company_id, dma_id);


--
-- Name: event_version event_version_pkey; Type: CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.event_version
    ADD CONSTRAINT event_version_pkey PRIMARY KEY (company_id, event_code, version);


--
-- Name: method method_pkey; Type: CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.method
    ADD CONSTRAINT method_pkey PRIMARY KEY (company_id, method_version);


--
-- Name: run run_pkey; Type: CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.run
    ADD CONSTRAINT run_pkey PRIMARY KEY (run_id);


--
-- Name: event_version_dma_id; Type: INDEX; Schema: ai; Owner: -
--

CREATE INDEX event_version_dma_id ON ai.event_version USING btree (company_id, dma_id);


--
-- Name: event_version_run; Type: INDEX; Schema: ai; Owner: -
--

CREATE INDEX event_version_run ON ai.event_version USING btree (run_id);


--
-- Name: method_one_current; Type: INDEX; Schema: ai; Owner: -
--

CREATE UNIQUE INDEX method_one_current ON ai.method USING btree (company_id) WHERE is_current;


--
-- Name: normal_profile_dma_id; Type: INDEX; Schema: ai; Owner: -
--

CREATE INDEX normal_profile_dma_id ON ai.normal_profile USING btree (company_id, dma_id, quantity, valid_from) WHERE (dma_id IS NOT NULL);


--
-- Name: normal_profile_meter; Type: INDEX; Schema: ai; Owner: -
--

CREATE INDEX normal_profile_meter ON ai.normal_profile USING btree (company_id, meter_code, quantity, valid_from) WHERE (meter_code IS NOT NULL);


--
-- Name: run_detect_once; Type: INDEX; Schema: ai; Owner: -
--

CREATE UNIQUE INDEX run_detect_once ON ai.run USING btree (company_id, data_until) WHERE (kind = 'DETECT'::text);


--
-- Name: run_seq; Type: INDEX; Schema: ai; Owner: -
--

CREATE UNIQUE INDEX run_seq ON ai.run USING btree (company_id, seq);


--
-- Name: series_dma_id_key; Type: INDEX; Schema: ai; Owner: -
--

CREATE UNIQUE INDEX series_dma_id_key ON ai.series USING btree (company_id, dma_id, quantity, grain, ts) WHERE (dma_id IS NOT NULL);


--
-- Name: series_meter_key; Type: INDEX; Schema: ai; Owner: -
--

CREATE UNIQUE INDEX series_meter_key ON ai.series USING btree (company_id, meter_code, quantity, grain, ts) WHERE (meter_code IS NOT NULL);


--
-- Name: event_version event_version_append_only; Type: TRIGGER; Schema: ai; Owner: -
--

CREATE TRIGGER event_version_append_only BEFORE DELETE OR UPDATE ON ai.event_version FOR EACH ROW EXECUTE FUNCTION ai.event_version_append_only();


--
-- Name: dma_status dma_status_run_id_fkey; Type: FK CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.dma_status
    ADD CONSTRAINT dma_status_run_id_fkey FOREIGN KEY (run_id) REFERENCES ai.run(run_id);


--
-- Name: event_version event_version_run_id_fkey; Type: FK CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.event_version
    ADD CONSTRAINT event_version_run_id_fkey FOREIGN KEY (run_id) REFERENCES ai.run(run_id);


--
-- Name: normal_profile normal_profile_run_id_fkey; Type: FK CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.normal_profile
    ADD CONSTRAINT normal_profile_run_id_fkey FOREIGN KEY (run_id) REFERENCES ai.run(run_id);


--
-- Name: series series_run_id_fkey; Type: FK CONSTRAINT; Schema: ai; Owner: -
--

ALTER TABLE ONLY ai.series
    ADD CONSTRAINT series_run_id_fkey FOREIGN KEY (run_id) REFERENCES ai.run(run_id);


--
-- PostgreSQL database dump complete
--



CREATE TABLE ai.seq_counter (
    company_id uuid NOT NULL PRIMARY KEY,
    last_seq bigint DEFAULT 0 NOT NULL
);


-- Kết quả theo khung giờ (tài liệu AI CHOT-PHIA-AI-KHUNG-GIO.md 22/12, mục 3). Mỗi khung một dòng, số về muộn thì ghi đè.
CREATE TABLE ai.period_summary (
    company_id uuid NOT NULL,
    meter_code text,
    dma_id uuid,
    quantity text NOT NULL,
    period text NOT NULL,
    period_name text NOT NULL,
    period_start timestamp with time zone NOT NULL,
    period_end timestamp with time zone NOT NULL,
    normal double precision,
    lower double precision,
    upper double precision,
    value double precision,
    deviation_pct double precision,
    anomaly_minutes integer DEFAULT 0 NOT NULL,
    status text NOT NULL CHECK (status IN ('NORMAL', 'HIGH', 'LOW', 'INSUFFICIENT', 'EXCLUDED')),
    note text,
    run_id bigint,
    CHECK ((meter_code IS NULL) <> (dma_id IS NULL))
);
CREATE UNIQUE INDEX period_summary_meter_key ON ai.period_summary (company_id, meter_code, quantity, period_start) WHERE meter_code IS NOT NULL;
CREATE UNIQUE INDEX period_summary_dma_id_key ON ai.period_summary (company_id, dma_id, quantity, period_start) WHERE dma_id IS NOT NULL;
