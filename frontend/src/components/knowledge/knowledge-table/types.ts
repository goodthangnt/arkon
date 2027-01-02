export type KnowledgeType = {
  id: string;
  slug: string;
  name: string;
  color: string;
  description?: string;
  sort_order: number;
  source_count?: number;
};

export type Department = {
  id: string;
  name: string;
};

export type Source = {
  id: string;
  title: string;
  file_name?: string;
  file_size?: number | null;
  url?: string | null;
  source_type?: string;
  status: "ready" | "processing" | "error" | "pending" | "plan_ready" | "awaiting_approval" | string;
  progress?: number;
  progress_message?: string | null;
  error_message?: string | null;
  page_count?: number;
  wiki_page_count?: number;
  extracted_token_count?: number;
  image_count?: number;
  knowledge_type_id?: string;
  knowledge_type_name?: string;
  knowledge_type_color?: string;
  department_ids?: string[];
  department_names?: string[];
  contributed_by_name?: string;
  /** The server allows this person to change the document. */
  can_edit: boolean;
  /** This person may approve or refuse the document, which waits for that. */
  can_review: boolean;
  /** This person sent the document, it was refused, and it can be sent again. */
  can_resubmit: boolean;
  preserve_verbatim?: boolean;
  pipeline_strategy?: string;
  pipeline_phase?: string;
  created_at: string;
  updated_at?: string;
};
