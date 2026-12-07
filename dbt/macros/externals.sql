{% macro stage_parquet(name) %}
    read_parquet('{{ env_var("FRRE_DATA_DIR", "data") | replace("\\", "/") }}/stage/{{ name }}/*.parquet', union_by_name=true)
{% endmacro %}
