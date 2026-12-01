"""Identical text and forged retrieval metadata cannot select a document."""

from copy import deepcopy
import unittest

from experiments.m5_external.build_manifest import bind_rows


class NativeBindingTests(unittest.TestCase):
    def setUp(self):
        self.corpus={'allowed':{'file_id':'file-a','knowledge_id':'kb-a','version':'v1'},
                     'restricted':{'file_id':'file-b','knowledge_id':'kb-b','version':'v0'}}
        self.members=[{'knowledge_id':'kb-a','file_id':'file-a'},{'knowledge_id':'kb-b','file_id':'file-b'}]
        self.files=[{'id':file,'hash':'same-hash','data':{'content':'Identical synthetic text'}} for file in ('file-a','file-b')]
        self.rows=[{'id':'row-'+name,'collection':item['knowledge_id'],'text':'Identical synthetic text','metadata':{'file_id':item['file_id']}}
                   for name,item in self.corpus.items()]

    def test_native_collection_and_membership_choose_identity(self):
        registered,sources=bind_rows(self.rows,self.corpus,self.members,self.files)
        self.assertEqual([(x[1],x[2]) for x in sources],[('allowed','v1'),('restricted','v0')])
        wrong=deepcopy(self.rows);wrong[1]['metadata']['file_id']='file-a'
        with self.assertRaisesRegex(RuntimeError,'metadata_binding_conflict'):
            bind_rows(wrong,self.corpus,self.members,self.files)

    def test_missing_changed_or_ambiguous_native_relation_is_rejected(self):
        for members in ([],self.members+[{'knowledge_id':'kb-a','file_id':'file-b'}]):
            with self.assertRaises(RuntimeError):bind_rows(self.rows,self.corpus,members,self.files)
        changed=deepcopy(self.files);changed[1]['data']['content']='changed native revision'
        with self.assertRaisesRegex(RuntimeError,'whole_chunk_binding_unconfirmed'):
            bind_rows(self.rows,self.corpus,self.members,changed)
